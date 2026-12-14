import json
import shlex
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'tools'))
import cmtime_token_report as report
import cmtime_sweep as sweep
import cmtime_control_matrix as matrix


def sample(seq,phase):
    return (f'udma_token_timing version=1 pid=12 tid=13 seq={seq} phase={phase} mode=table '
            'attempted=15 status=ok errno=0 ummu_rc=0 cmd_rc=0 clock_ok=1 '
            'total_wall_ns=8500000 total_cpu_ns=100000 calloc_wall_ns=1000 calloc_cpu_ns=1000 '
            'ummu_wall_ns=8400000 ummu_cpu_ns=70000 token_cmd_wall_ns=6000 token_cmd_cpu_ns=4000')


def fixture():
    return '\n'.join(['token_timing_context version=1 pid=12 role=server mgmt_proto=ub connections=100 '
                      'segment_bytes=4096 seg_pre_jetty=0 token_id_mode=table tp_aware=1',
                      'stage_samples_ns alloc_token_id 8501000',sample(1,'warmup'),sample(2,'measure'),
                      'udma_token_timing_summary version=1 pid=12 records=2 dropped=0 incomplete=0 clock_errors=0'])


class TokenReportTest(unittest.TestCase):
    def read(self,text,**kwargs):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'run.log'
            path.write_text(text)
            return report.read_log(path,**kwargs)

    def test_phase_filter_shared_count_and_parent(self):
        rows,parents=self.read(fixture(),require_parent=True)
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['phase'],'measure')
        self.assertEqual(parents[0]['wrapper_and_trace_overhead_ns'],1000)

    def test_unpatched_provider_fails_clearly(self):
        with self.assertRaisesRegex(ValueError,'patched UDMA'):
            self.read(fixture().splitlines()[0])

    def test_api_is_nested_per_sample(self):
        text=fixture().replace('stage_samples_ns alloc_token_id 8501000',
            'stage_samples_ns alloc_token_id 8501000\nstage_samples_ns alloc_token_id_api 8500900')
        rows,_=self.read(text,require_parent=True)
        self.assertEqual(rows[0]['outer_minus_api_ns'],100)
        self.assertEqual(rows[0]['api_minus_provider_ns'],900)
        with self.assertRaisesRegex(ValueError,'not nested'):
            self.read(text.replace('8500900','8499999'))

    def test_equal_sums_cannot_mask_non_nested_records(self):
        text=fixture().replace('seg_pre_jetty=0','seg_pre_jetty=1').replace('connections=100','connections=2')
        text=text.replace('8501000','8499000 8501000').replace('phase=warmup','phase=measure')
        with self.assertRaisesRegex(ValueError,'do not cover'):
            self.read(text,require_parent=True)

    def test_measured_count_must_match_layout(self):
        with self.assertRaisesRegex(ValueError,'differs from 100'):
            self.read(fixture().replace('seg_pre_jetty=0','seg_pre_jetty=1'))

    def test_missing_parent_is_rejected_on_request(self):
        text=fixture().replace('stage_samples_ns alloc_token_id 8501000\n','')
        with self.assertRaisesRegex(ValueError,'parent samples'):
            self.read(text,require_parent=True)
        with self.assertRaisesRegex(ValueError,'missing benchmark PID context'):
            self.read('\n'.join(fixture().splitlines()[1:]),require_parent=True)

    def test_duplicate_samples_are_rejected(self):
        with self.assertRaisesRegex(ValueError,'duplicate token samples'):
            self.read(fixture().replace('seq=2','seq=1'))

    def test_parent_cannot_be_shorter_than_provider(self):
        with self.assertRaisesRegex(ValueError,'do not cover'):
            self.read(fixture().replace('8501000','1'))

    def test_control_matrices_match_except_protocol_address(self):
        with tempfile.TemporaryDirectory() as folder:
            argv=['matrix','--server-ssh','bench-server','--server-ip','192.0.2.10',
                  '--server-eid','::1','--device','udma0','--binary','/opt/urma_cmtime','--out',folder]
            saved=sys.argv
            try:
                sys.argv=argv
                self.assertEqual(matrix.main(),0)
            finally:
                sys.argv=saved
            for memory in ('noSEG','shared4K'):
                cfgs=[sweep.read_config(Path(folder)/f'{protocol}-{memory}.json') for protocol in ('tcp','ub')]
                jobs=[list(sweep.schedule(cfg)) for cfg in cfgs]
                self.assertEqual(len(jobs[0]),270)
                for protocol,cfg,rows in zip(('tcp','ub'),cfgs,jobs):
                    self.assertEqual({row['process_pairs'] for row in rows},{1,4,16})
                    cmd=sweep.test_command(cfg,'server',rows[-1],0)
                    remote_argv=shlex.split(cmd[-1])
                    self.assertIn('--mgmt-proto' if protocol=='ub' else '--port',remote_argv)
                    self.assertEqual(rows[-1]['seg_pre_jetty'],0)
                self.assertEqual(cfgs[0]['scenarios'],cfgs[1]['scenarios'])
                comparable=[]
                for cfg in cfgs:
                    cfg=json.loads(json.dumps(cfg))
                    del cfg['mgmt_proto']
                    del cfg['server']['address']
                    del cfg['server']['bind']
                    comparable.append(cfg)
                self.assertEqual(*comparable)


if __name__=='__main__':
    unittest.main()
