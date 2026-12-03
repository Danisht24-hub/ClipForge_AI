import argparse
from pathlib import Path
from pipeline.dashboard import serve

if __name__=='__main__':
    parser=argparse.ArgumentParser(description='ClipForge local dashboard')
    parser.add_argument('--config',default='config.yaml')
    parser.add_argument('--port',type=int,default=8765)
    parser.add_argument('--allow-control',action='store_true')
    args=parser.parse_args()
    serve(Path(__file__).resolve().parent,args.config,args.port,args.allow_control)
