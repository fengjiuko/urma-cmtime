import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(REPO/'tools'))
import cmtime_patch_udma as patcher
import cmtime_token_report as report


@unittest.skipUnless(sys.platform.startswith('linux') and shutil.which('gcc'),'Linux gcc is required')
class ProviderTimingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary=tempfile.TemporaryDirectory()
        cls.sdk=Path(cls.temporary.name)
        cls.folder=cls.sdk/patcher.REL
        cls.folder.mkdir(parents=True)
        fixtures=REPO/'tests/fixtures'
        for name in ('udma_u_tid.c','udma_u_tid.h','ummu_api.h','token_provider_harness.c'):
            shutil.copyfile(fixtures/name,cls.folder/name)
        assert patcher.apply(cls.sdk,True)=='patch applies cleanly'
        assert not (cls.folder/'udma_token_timing.h').exists()
        assert patcher.apply(cls.sdk,False)=='applied'
        assert patcher.apply(cls.sdk,True)=='already applied'
        for suffix,extra in (('',[]),('-small',['-DUDMA_TT_CAPACITY=2'])):
            subprocess.run(['gcc','-std=gnu99','-Wall','-Wextra','-Werror','-Wformat=2',
                            '-Wformat-signedness','-pthread','-I',str(cls.folder),*extra,
                            str(cls.folder/'token_provider_harness.c'),'-o',str(cls.sdk/('harness'+suffix))],check=True)

    @classmethod
    def tearDownClass(cls):
        cls.temporary.cleanup()

    def run_provider(self,scenario='ummu-slow',table=1,count=2,threads=1,enabled=True,small=False):
        env={**os.environ,'UDMA_TOKEN_TIMING':'1' if enabled else '0','UDMA_TOKEN_TIMING_PHASE':'measure'}
        result=subprocess.run([str(self.sdk/('harness-small' if small else 'harness')),scenario,str(table),str(count),str(threads)],
                              env=env,capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertTrue(result.stderr.startswith('HARNESS_BEFORE_EXIT\n'))
        records=[]
        summary={}
        for line in result.stderr.splitlines():
            if line.startswith('udma_token_timing '): records.append(dict(field.split('=',1) for field in line.split()[1:]))
            if line.startswith('udma_token_timing_summary '): summary=dict(field.split('=',1) for field in line.split()[1:])
        return result,records,summary

    def test_split_known_delay_between_ummu_and_command(self):
        for table in (0,1):
            for scenario in ('ummu-slow','cmd-slow'):
                with self.subTest(table=table,scenario=scenario):
                    _,rows,summary=self.run_provider(scenario,table)
                    self.assertEqual(len(rows),2)
                    self.assertEqual(summary['dropped'],'0')
                    for row in rows:
                        self.assertEqual(row['mode'],'table' if table else 'entry')
                        self.assertEqual(row['attempted'],'15')
                        self.assertEqual(int(row['total_wall_ns']),8406300)
                        self.assertEqual(int(row['ummu_wall_ns']),8400000 if scenario=='ummu-slow' else 6000)
                        self.assertEqual(int(row['token_cmd_wall_ns']),8400000 if scenario=='cmd-slow' else 6000)
                        self.assertEqual(int(row['total_cpu_ns']),74300)
                        self.assertEqual(row['errno'],'77')

    def test_failure_cleanup_and_errno_preserved(self):
        for scenario,attempted in [('calloc-failure',3),('ummu-failure',7),('overflow',7),('cmd-failure',15)]:
            with self.subTest(scenario=scenario):
                _,rows,_=self.run_provider(scenario)
                self.assertTrue(all(row['status']=='failed' and int(row['attempted'])==attempted for row in rows))

    def test_disabled_has_no_clock_reads_or_trace_output(self):
        _,rows,summary=self.run_provider(enabled=False)
        self.assertEqual(rows,[])
        self.assertEqual(summary,{})

    def test_concurrent_records_are_complete_and_unique(self):
        _,rows,summary=self.run_provider(count=25,threads=4)
        self.assertEqual(len(rows),100)
        self.assertEqual(len({row['seq'] for row in rows}),100)
        self.assertEqual(len({row['tid'] for row in rows}),4)
        self.assertEqual(summary['incomplete'],'0')

    def test_clock_failure_is_reported(self):
        _,rows,summary=self.run_provider('clock-failure')
        self.assertEqual(summary['clock_errors'],'2')
        self.assertTrue(all(row['clock_ok']=='0' for row in rows))

    def test_buffer_overflow_is_explicit(self):
        _,rows,summary=self.run_provider(count=5,small=True)
        self.assertEqual(len(rows),2)
        self.assertEqual(summary['dropped'],'3')

    def test_report_reads_actual_patched_provider_records(self):
        result,_,_=self.run_provider()
        path=self.sdk/'actual.log'
        path.write_text(result.stdout+result.stderr)
        rows,_=report.read_log(path)
        summary=report.summarize(rows)
        self.assertEqual(len(rows),2)
        mmu=next(row for row in summary if row['stage']=='ummu')
        self.assertEqual(mmu['avg_wall_us'],8400)
        self.assertEqual(mmu['avg_thread_cpu_us'],70)
        self.assertEqual(mmu['avg_wall_minus_cpu_us'],8330)
        with patch.object(sys,'argv',['token-report',str(path),'--out',str(self.sdk/'report')]):
            self.assertEqual(report.main(),0)
        self.assertTrue((self.sdk/'report/token-summary.csv').is_file())

    def test_report_rejects_trace_loss(self):
        result,_,_=self.run_provider(count=5,small=True)
        path=self.sdk/'truncated.log'
        path.write_text(result.stdout+result.stderr)
        with self.assertRaisesRegex(ValueError,'trace loss'):
            report.read_log(path)


if __name__=='__main__':
    unittest.main()
