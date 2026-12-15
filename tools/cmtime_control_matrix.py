#!/usr/bin/env python3
"""Generate matched TCP/UB management-channel concurrency matrices."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

from cmtime_sweep import read_config


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--server-ssh',required=True,help='SSH alias or user@host; run this tool on the client coordinator')
    parser.add_argument('--server-ip',required=True,help='Server business-interface IP for TCP management')
    parser.add_argument('--server-eid',required=True,help='Server native UDMA EID for UB management')
    parser.add_argument('--device',required=True)
    parser.add_argument('--binary',required=True,help='Absolute benchmark path shared by both nodes')
    parser.add_argument('--eid-index',type=int,default=0)
    parser.add_argument('--cpus',help='Comma-separated local-NUMA CPU IDs, one CPU per simultaneous process')
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--tp-matrix', action='store_true',
                        help='Generate one interleaved six-case TP matrix per protocol')
    args=parser.parse_args()
    try:
        cpus=[] if not args.cpus else list(map(int,args.cpus.split(',')))
        if len(cpus)!=len(set(cpus)):
            raise ValueError('CPU IDs must be distinct')
        if not Path(args.binary).is_absolute():
            raise ValueError('--binary must be an absolute path')
        pending=[]
        layouts = [('tp-matrix', 0)] if args.tp_matrix else [('noSEG', 0), ('shared4K', 4096)]
        for memory,size in layouts:
            for protocol,address in (('tcp',args.server_ip),('ub',args.server_eid)):
                cfg={'server':{'ssh':args.server_ssh,'address':address,'binary':args.binary,
                               'device':args.device,'eid_index':args.eid_index,'cpus':cpus},
                     'client':{'binary':args.binary,'device':args.device,'eid_index':args.eid_index,'cpus':cpus},
                     'mgmt_proto':protocol,'base_port':18515,'base_jetty_id':21115,
                     'startup_timeout_s':20,'cmtime_timeout_ms':120000,'process_timeout_s':300,
                     'verify':False,'live_metrics':False,'tp_aware':not args.tp_matrix,'tp_matrix':args.tp_matrix,'segment_bytes':size,
                     'seg_pre_jetty':False,'token_id_mode':'table',
                     'scenarios':[{'name':'concurrent-setup','connections':[1,10,100],
                                   'process_pairs':[1] if args.tp_matrix else [1,4,16],'repeats':30,'settle_s':2}]}
                name=f'{protocol}-{memory}.json'
                with tempfile.TemporaryDirectory() as validation:
                    path=Path(validation)/name
                    path.write_text(json.dumps(cfg),encoding='utf-8')
                    read_config(path)
                pending.append((name,cfg))
        for name,_ in pending:
            if (args.out/name).exists():
                raise ValueError(f'Refusing to overwrite existing matrix: {args.out/name}')
        args.out.mkdir(parents=True,exist_ok=True)
        for name,cfg in pending:
            path=args.out/name
            path.write_text(json.dumps(cfg,indent=2)+'\n',encoding='utf-8')
            print(path)
        print('These matrices create concurrent connection setup; background data traffic is configured separately.')
        return 0
    except (OSError,ValueError) as exc:
        print(exc,file=sys.stderr)
        return 1


if __name__=='__main__':
    sys.exit(main())
