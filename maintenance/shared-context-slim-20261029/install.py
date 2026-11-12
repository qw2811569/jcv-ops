from pathlib import Path
import fcntl,hashlib,importlib.util,json,os,subprocess
B=Path(__file__).resolve().parent
R=Path('/home/chenkuichen/.config/jcv-development')
spec=importlib.util.spec_from_file_location('old_shared',R/'shared-context.py');old=importlib.util.module_from_spec(spec);spec.loader.exec_module(old)
with (R/'autosync/sync.lock').open('a') as sync_lock:
 fcntl.flock(sync_lock,fcntl.LOCK_EX)
 with old.locked(R):
  state,raw,page=old.checked(R)
  assert raw==(B/'state.json').read_bytes(), 'authority advanced; stop without installing'
  for name in ['shared-context.py','autosync/sync.py','autosync/remote-apply.py']:
   assert (R/name).read_bytes()==(B/'before'/name).read_bytes(), 'source changed: '+name
  for name in ['shared-context.py','autosync/sync.py','autosync/remote-apply.py']:
   mode=(R/name).stat().st_mode & 0o777
   old.write_atomic(R/name,(B/name).read_text());os.chmod(R/name,mode)
 cp=subprocess.run(['python3','-B',str(R/'shared-context.py'),'refresh-layout','--receipt',str(R/'evidence/shared-context-slim-20261029/layout-native-receipt-v2.json')],text=True,capture_output=True)
 (B/'refresh-layout.log').write_text(cp.stdout+cp.stderr)
 print(cp.stdout,cp.stderr,end='')
 if cp.returncode:raise SystemExit(cp.returncode)
