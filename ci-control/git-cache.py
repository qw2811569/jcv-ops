#!/usr/bin/python3
"""Persistent P1 object cache. All source Git runs unprivileged and read-only."""
import datetime,fcntl,hashlib,json,os,pathlib,pwd,re,shutil,subprocess,sys,time
CACHE=pathlib.Path('/srv/jcv-ci/git-cache')
MIRROR=CACHE/'portfolio-dashboard.git'
GENERATIONS=CACHE/'generations'
JOB=pathlib.Path('/srv/jcv-ci/job')
DROPIN=pathlib.Path('/etc/systemd/system/jcv-ci-runner.service.d/20-git-cache.conf')
UID=pwd.getpwnam('jcvci').pw_uid;GID=pwd.getpwnam('jcvci').pw_gid
ROOT_UID=ROOT_GID=0
REPO='https://github.com/qw2811569/portfolio-dashboard'
STARTED=time.monotonic();DEADLINE=STARTED+480
TRACE=[]

def stamp():return datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d(%a) %H:%M:%S UTC')
def sha(p):
 h=hashlib.sha256()
 with p.open('rb') as f:
  for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
 return h.hexdigest()
def allocated():
 r=subprocess.run(['du','-s','-B1',str(CACHE)],capture_output=True,text=True,timeout=15,check=True)
 return int(r.stdout.split()[0])
def git(args,write=None,source=False,alternate=None,timeout=120,input_text=None,raw=False):
 remaining=DEADLINE-time.monotonic()
 if remaining<5:raise TimeoutError('cache operation budget exhausted')
 budget=max(1,int(min(timeout,remaining-3)))
 env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','GIT_NO_REPLACE_OBJECTS':'1','GIT_TERMINAL_PROMPT':'0','LC_ALL':'C'}
 if alternate:env['GIT_ALTERNATE_OBJECT_DIRECTORIES']=str(alternate/'objects')
 cmd=['systemd-run','--quiet','--wait','--collect','--pipe','--unit=jcv-ci-git-cache-'+str(os.getpid())+'-'+str(time.time_ns()),
 '--property=User=jcvci','--property=Group=jcvci','--property=NoNewPrivileges=yes','--property=ProtectSystem=strict','--property=ProtectHome=yes',
 '--property=PrivateTmp=yes','--property=PrivateDevices=yes','--property=PrivateNetwork=yes','--property=KillMode=control-group',
 '--property=TimeoutStopSec=5','--property=LimitFSIZE=4G','--property=MemoryMax=4G','--property=TasksMax=128','--property=AllowedCPUs=0-5','--property=RuntimeMaxSec='+str(budget)]
 if write:cmd.append('--property=ReadWritePaths='+str(write))
 if not source:cmd.append('--property=InaccessiblePaths='+str(JOB))
 for k,v in env.items():cmd.append('--setenv='+k+'='+v)
 cmd+=['/usr/bin/git','-c','safe.directory=*','-c','core.hooksPath=/dev/null','-c','core.fsmonitor=false','-c','gc.auto=0','-c','maintenance.auto=false','-c','fetch.unpackLimit=1','-c','transfer.fsckObjects=true','-c','fetch.fsckObjects=true',*args]
 step=next((x for x in args if x in ['init','config','bundle','for-each-ref','fetch','update-ref','fsck','rev-list','rev-parse','hash-object','repack','checkout','diff','ls-tree']),'git')
 if step=='bundle':step+='/' + args[args.index('bundle')+1]
 began=time.monotonic()
 try:
  r=subprocess.run(cmd,capture_output=True,text=not raw,timeout=budget+10,input=input_text)
  TRACE.append({'step':step,'role':'A' if source else 'B','seconds':round(time.monotonic()-began,3),'returncode':r.returncode,'timedOut':False});return r
 except subprocess.TimeoutExpired:
  TRACE.append({'step':step,'role':'A' if source else 'B','seconds':round(time.monotonic()-began,3),'returncode':None,'timedOut':True});raise
def require(r,label):
 if r.returncode:raise RuntimeError(label+' failed rc='+str(r.returncode))
 return r.stdout.strip()
def paths(p):
 out=[]
 for root,ds,fs in os.walk(p,followlinks=False):
  for n in ds+fs:
   q=pathlib.Path(root)/n
   if q.is_symlink():raise RuntimeError('generation symlink rejected')
  out.extend(pathlib.Path(root)/n for n in fs if n!='manifest.json')
  if len(out)>20000:raise RuntimeError('generation inventory limit')
 return sorted(out)
def forbidden(p):
 return any((p/x).exists() for x in ['shallow','objects/info/alternates','objects/info/http-alternates']) or any(p.glob('objects/pack/*.promisor')) or bool(list((p/'refs/replace').glob('**/*')))
def current():
 if not MIRROR.is_symlink():return None
 p=MIRROR.resolve()
 if p.parent!=GENERATIONS or not p.is_dir():raise RuntimeError('current cache target differs')
 return p

def validated(p,full=False):
 if not p or forbidden(p):return False
 if full:
  for args in [['fsck','--full','--no-dangling'],['rev-list','--objects','--all','--missing=error','--quiet'],['rev-parse','--verify','refs/remotes/origin/main^{commit}']]:
   if git(['--git-dir='+str(p),*args]).returncode:return False
  return not require(git(['--git-dir='+str(p),'for-each-ref','--format=%(refname)','refs/replace']),'replacement-ref check')
 try:
  manifest=json.loads((p/'manifest.json').read_text())
  inventory=paths(p)
  if [str(x.relative_to(p)) for x in inventory]!=[x['path'] for x in manifest['files']]:return False
  return all(x.stat().st_uid==ROOT_UID and x.stat().st_mode&0o022==0 and x.stat().st_size==r['size'] and sha(x)==r['sha256'] for x,r in zip(inventory,manifest['files']))
 except (OSError,ValueError,KeyError):return False

def own(p,writable=False):
 for root,ds,fs in os.walk(p,followlinks=False):
  for n in ds+fs:
   q=pathlib.Path(root)/n
   if q.is_symlink():raise RuntimeError('generation symlink rejected')
   # Existing pack hardlinks remain root-owned/read-only even during stage build.
   if writable and q.is_file() and q.stat().st_nlink>1:continue
   os.chown(q,UID if writable else ROOT_UID,GID if writable else ROOT_GID);os.chmod(q,0o755 if q.is_dir() else 0o644)
 os.chown(p,UID if writable else ROOT_UID,GID if writable else ROOT_GID);os.chmod(p,0o755)
def disable(reason):
 DROPIN.parent.mkdir(parents=True,exist_ok=True)
 DROPIN.write_text('[Service]\nUnsetEnvironment=GIT_ALTERNATE_OBJECT_DIRECTORIES\n')
 subprocess.run(['systemctl','daemon-reload'],check=True,capture_output=True,timeout=15)
 return {'cacheEnabled':False,'reason':reason}
def prepare():
 try:p=current();good=validated(p)
 except Exception:good=False
 if not good:return disable('cache missing or validation failed; cold checkout')
 DROPIN.parent.mkdir(parents=True,exist_ok=True)
 DROPIN.write_text('[Service]\nEnvironment=GIT_ALTERNATE_OBJECT_DIRECTORIES='+str(p/'objects')+'\n')
 subprocess.run(['systemctl','daemon-reload'],check=True,capture_output=True,timeout=15)
 return {'cacheEnabled':True,'generation':p.name,'packBytes':sum(x.stat().st_size for x in p.glob('objects/pack/*.pack'))}

def cache_units_active():
 r=subprocess.run(['systemctl','list-units','--all','--type=service','--state=active,activating,deactivating','--no-legend','--plain','--no-pager','jcv-ci-git-cache-*'],capture_output=True,text=True,timeout=10)
 if r.returncode:raise RuntimeError('cannot inspect cache-unit lease')
 return bool(r.stdout.strip())
def remove_owned(p,keep):
 if keep and p.resolve()==keep.resolve():raise RuntimeError('refuse to remove current generation')
 allowed=(p.parent==CACHE and re.fullmatch(r'(incoming|publish|fault)-[0-9]+(?:\.git)?',p.name)) or (p.parent==GENERATIONS and re.fullmatch(r'gen-[0-9]+\.git',p.name))
 if not allowed:raise RuntimeError('cleanup path outside owned cache namespace')
 if p.is_symlink() or not p.is_dir():p.unlink(missing_ok=True)
 else:shutil.rmtree(p)
def sweep():
 if cache_units_active():raise RuntimeError('cache units active; cleanup denied')
 keep=current();removed=[]
 for parent in [CACHE,GENERATIONS]:
  if parent.is_symlink():raise RuntimeError('cache cleanup root symlink')
  for p in list(parent.iterdir()):
   match=(parent==CACHE and re.fullmatch(r'(incoming|publish|fault)-[0-9]+(?:\.git)?',p.name)) or (parent==GENERATIONS and re.fullmatch(r'gen-[0-9]+\.git',p.name))
   if match and (not keep or p.resolve()!=keep.resolve()):remove_owned(p,keep);removed.append(p.name)
 return {'removed':removed,'retainedGeneration':keep.name if keep else None}
def free_bytes():return os.statvfs(CACHE).f_bavail*os.statvfs(CACHE).f_frsize

def refresh():
 swept=sweep()
 if free_bytes()<40*1024**3:return {'cacheEnabled':False,'reason':'cache refresh skipped below 40GiB; existing cache retained',**swept}
 source=JOB/'work/portfolio-dashboard/portfolio-dashboard/.git'
 if not source.is_dir() or source.is_symlink() or not source.resolve().is_relative_to((JOB/'work').resolve()):return {'cacheEnabled':False,'reason':'workspace absent',**swept}
 if forbidden(source):return {'cacheEnabled':False,'reason':'shallow/partial/alternate workspace rejected',**swept}
 origin=require(git(['--git-dir='+str(source),'config','--get','remote.origin.url'],source=True),'source identity')
 if origin.rstrip('/').removesuffix('.git')!=REPO:raise RuntimeError('source repository mismatch')
 base=current();base=base if validated(base) else None
 incoming=None;stage=None;temp=None;published=False
 begin=time.monotonic()
 try:
  incoming=CACHE/('incoming-'+str(time.time_ns()));incoming.mkdir();os.chown(incoming,UID,GID)
  bundle=incoming/'update.bundle';stage=GENERATIONS/('gen-'+str(time.time_ns())+'.git');stage.mkdir();os.chown(stage,UID,GID)
  tips=[]
  if base:tips=require(git(['--git-dir='+str(base),'for-each-ref','--count=10001','--format=%(objectname)','refs/remotes/origin','refs/tags']),'base tips').splitlines()
  if len(tips)>10000:raise RuntimeError('cache ref count limit')
  result=git(['--git-dir='+str(source),'bundle','create',str(bundle),'--remotes=origin','--tags','--stdin'],write=incoming,source=True,alternate=base,timeout=240,input_text=''.join('^'+x+'\n' for x in sorted(set(tips))))
  empty=result.returncode!=0 and 'Refusing to create empty bundle' in result.stderr
  if result.returncode and not empty:raise RuntimeError('source bundle failed')
  if forbidden(source):raise RuntimeError('source shape changed during bundle')
  refs=require(git(['--git-dir='+str(source),'for-each-ref','--count=10001','--format=%(objectname) %(refname)','refs/remotes/origin','refs/tags'],source=True,alternate=base),'source refs').splitlines()
  if len(refs)>10000 or not any(x.endswith(' refs/remotes/origin/main') for x in refs):raise RuntimeError('source main/ref count invalid')
  bundlebytes=bundle.stat().st_size if bundle.is_file() else 0
  # LimitFSIZE caps the transport at 4GiB; preserve 30GiB before allocating a second copy.
  if free_bytes()<30*1024**3+2*bundlebytes+256*1024**2:raise RuntimeError('bundle-stage low water')
  require(git(['init','--bare',str(stage)],write=stage),'stage init')
  if base:
   for x in (base/'objects/pack').iterdir():
    if x.is_file() and x.suffix in ['.pack','.idx','.rev','.bitmap']:os.link(x,stage/'objects/pack'/x.name)
   # Private prerequisite refs cannot conflict with a renamed upstream branch.
   (stage/'packed-refs').write_text(''.join(oid+' refs/jcv-prereq/'+str(i).zfill(6)+'\n' for i,oid in enumerate(sorted(set(tips)))))
  if not empty:
   if bundle.is_symlink() or not bundle.is_file():raise RuntimeError('bundle path differs')
   require(git(['--git-dir='+str(stage),'bundle','verify',str(bundle)]),'bundle verification')
   require(git(['--git-dir='+str(stage),'fetch','--no-tags','--no-auto-maintenance',str(bundle),'+refs/remotes/origin/*:refs/remotes/origin/*','+refs/tags/*:refs/tags/*'],write=stage,timeout=180),'stage bundle fetch')
  wanted={}
  for row in refs:
   oid,ref=row.split(' ',1)
   if len(oid)!=40 or any(c not in '0123456789abcdef' for c in oid) or not (ref.startswith('refs/remotes/origin/') or ref.startswith('refs/tags/')):raise RuntimeError('source ref shape differs')
   wanted[ref]=oid
  present=require(git(['--git-dir='+str(stage),'for-each-ref','--format=%(refname)','refs/remotes/origin','refs/tags','refs/jcv-prereq']),'stage refs').splitlines()
  updates=['start']+['delete '+ref for ref in present if ref not in wanted]+['update '+ref+' '+oid for ref,oid in wanted.items()]+['prepare','commit']
  require(git(['--git-dir='+str(stage),'update-ref','--stdin'],write=stage,input_text='\n'.join(updates)+'\n'),'stage ref transaction')
  repacked=False
  if len(list(stage.glob('objects/pack/*.pack')))>50:
   if free_bytes()<30*1024**3+int(sum(x.stat().st_size for x in stage.glob('objects/pack/*.pack'))*1.2)+256*1024**2:raise RuntimeError('pack consolidation low water')
   require(git(['--git-dir='+str(stage),'repack','-a','-d','--max-pack-size=3g'],write=stage,timeout=180),'stage pack consolidation');repacked=True
  if not validated(stage,full=True):raise RuntimeError('stage integrity failed; see step trace')
  (stage/'config').write_text('[core]\n\trepositoryformatversion = 0\n\tbare = true\n[gc]\n\tauto = 0\n[maintenance]\n\tauto = false\n')
  own(stage)
  files=[{'path':str(x.relative_to(stage)),'size':x.stat().st_size,'sha256':sha(x)} for x in paths(stage)]
  (stage/'manifest.json').write_text(json.dumps({'at':stamp(),'files':files},sort_keys=True)+'\n')
  if not validated(stage):raise RuntimeError('manifest validation failed')
  if free_bytes()<30*1024**3:raise RuntimeError('post-build low water; publication denied')
  temp=CACHE/('publish-'+str(time.time_ns()));temp.symlink_to(stage);temp.replace(MIRROR);published=True
  return {'cacheEnabled':True,'generation':stage.name,'previousGeneration':base.name if base else None,'bundleBytes':bundlebytes,'bundleEmpty':empty,'packBytes':sum(x.stat().st_size for x in stage.glob('objects/pack/*.pack')),'seconds':round(time.monotonic()-begin,3),'fsckPass':True,'completeHistory':True,'repacked':repacked,'allocatedBeforeTransportCleanupBytes':allocated(),**swept}
 finally:
  # Orphans still running imply a live mount/FD lease; the next sweep will recover them.
  if not cache_units_active():
   keep=current()
   for p in [temp,incoming,stage if not published else None]:
    if p and (p.exists() or p.is_symlink()):remove_owned(p,keep)

def compare(expected_head,expected_tree,expected_list):
 for value,length in [(expected_head,40),(expected_tree,40),(expected_list,64)]:
  if len(value)!=length or any(c not in '0123456789abcdef' for c in value):raise ValueError('invalid expected digest')
 p=current()
 if not validated(p):raise RuntimeError('cache validation absent')
 probe=JOB/'work/git-cache-main-probe'
 if probe.exists():raise RuntimeError('probe already exists')
 probe.mkdir();os.chown(probe,UID,GID)
 require(git(['init',str(probe)],write=probe,source=True),'probe init')
 for args in [
  ['-C',str(probe),'update-ref','refs/remotes/origin/main',expected_head],
  ['-C',str(probe),'checkout','--detach','origin/main'],
  ['-C',str(probe),'fsck','--full','--no-dangling'],
  ['-C',str(probe),'diff','--exit-code','HEAD','--']]:
  require(git(args,write=probe,source=True,alternate=p),'independent-main probe')
 actual_tree=require(git(['-C',str(probe),'rev-parse','HEAD^{tree}'],source=True,alternate=p),'probe tree')
 listing=git(['-C',str(probe),'ls-tree','-r','-z','HEAD'],source=True,alternate=p,raw=True)
 if listing.returncode:raise RuntimeError('probe listing failed')
 actual_list=hashlib.sha256(listing.stdout).hexdigest()
 return {'expectedHead':expected_head,'expectedTree':expected_tree,'workspaceTree':actual_tree,'expectedListSha256':expected_list,'actualListSha256':actual_list,'workspaceMatchesIndependentOriginMain':actual_tree==expected_tree and actual_list==expected_list,'fsckPass':True,'generation':p.name}

def fault_probe():
 p=current()
 if not validated(p):raise RuntimeError('fault baseline absent')
 scratch=CACHE/('fault-'+str(time.time_ns())+'.git');scratch.mkdir();os.chown(scratch,UID,GID)
 require(git(['init','--bare',str(scratch)],write=scratch),'fault init')
 for x in (p/'objects/pack').iterdir():
  if x.is_file() and x.suffix in ['.pack','.idx','.rev','.bitmap']:os.link(x,scratch/'objects/pack'/x.name)
 refs=require(git(['--git-dir='+str(p),'for-each-ref','--format=%(objectname) %(refname)','refs/remotes/origin','refs/tags']),'fault refs')
 (scratch/'packed-refs').write_text(refs+'\n')
 head=require(git(['--git-dir='+str(p),'rev-parse','refs/remotes/origin/main']),'fault main')
 (scratch/'shallow').write_text(head+'\n')
 shallow_rejected=not validated(scratch,full=True);(scratch/'shallow').unlink()
 promisor=scratch/'objects/pack/probe.promisor';promisor.write_text('')
 promisor_rejected=not validated(scratch,full=True);promisor.unlink()
 pack=next(scratch.glob('objects/pack/*.pack'));original=p/'objects/pack'/pack.name
 prefix=original.open('rb').read(64)
 pack.unlink();pack.write_bytes(prefix) # Replace the hardlink before corrupting our copy.
 corrupt_rejected=not validated(scratch,full=True)
 disable('native damaged-copy fallback probe')
 envtext=subprocess.run(['systemctl','show','jcv-ci-runner.service','-p','Environment','--value'],capture_output=True,text=True,check=True).stdout
 envabsent='GIT_ALTERNATE_OBJECT_DIRECTORIES=' not in envtext
 restored=prepare()['cacheEnabled']
 denied=git(['--git-dir='+str(p),'hash-object','-w','--stdin'],write=p,input_text='jcv-cache-write-denied-'+str(time.time_ns())).returncode!=0
 shutil.rmtree(scratch)
 return {'shallowRejected':shallow_rejected,'promisorRejected':promisor_rejected,'truncatedPackCopyRejected':corrupt_rejected,'alternateEnvironmentAbsent':envabsent,'healthyGenerationRestored':restored,'workerWriteDenied':denied,'passProbe':all([shallow_rejected,promisor_rejected,corrupt_rejected,envabsent,restored,denied])}

def run(op):
 if subprocess.run(['systemctl','is-active','jcv-ci-runner.service'],capture_output=True).returncode==0:raise RuntimeError('active worker lease')
 if op=='sweep':return sweep()
 if op=='refresh':return refresh()
 if op=='prepare':return prepare()
 if op=='compare':return compare(*sys.argv[2:])
 if op=='fault-probe':return fault_probe()
 if op=='disable':return disable('supervisor cache failure; cold checkout')
 if op=='inspect':
  p=current()
  return {'cacheEnabled':validated(p),'fullIntegrity':validated(p,full=True),'generation':p.name if p else None,'originMainHead':require(git(['--git-dir='+str(p),'rev-parse','refs/remotes/origin/main']),'main head') if p else None,'originMainTree':require(git(['--git-dir='+str(p),'rev-parse','refs/remotes/origin/main^{tree}']),'main tree') if p else None,'allocatedCacheBytes':allocated(),'pythonVersion':sys.version.split()[0],'gitVersion':require(git(['--version']),'git version')}
 raise ValueError('unsupported operation')
if __name__=='__main__':
 rc=0
 try:
  if os.geteuid()!=0:raise RuntimeError('root supervisor required')
  CACHE.mkdir(parents=True,exist_ok=True,mode=0o755);GENERATIONS.mkdir(exist_ok=True)
  if CACHE.is_symlink() or CACHE.stat().st_uid!=0:raise RuntimeError('cache owner differs')
  lease=(CACHE/'cache.lock').open('a');fcntl.flock(lease,fcntl.LOCK_EX|fcntl.LOCK_NB)
  row={'at':stamp(),'op':sys.argv[1],**run(sys.argv[1]),'operationSeconds':round(time.monotonic()-STARTED,3),'steps':TRACE}
 except Exception as e:
  rc=2
  row={'at':stamp(),'op':sys.argv[1],'cacheEnabled':False,'error':type(e).__name__,'reason':str(e)[:160] if isinstance(e,(RuntimeError,TimeoutError,ValueError)) else 'cache operation error','operationSeconds':round(time.monotonic()-STARTED,3),'steps':TRACE}
 print(json.dumps(row),flush=True)
 try:
  with (CACHE/'receipts.jsonl').open('a') as f:f.write(json.dumps(row)+'\n')
 except OSError:pass # The supervisor also records stdout; cache logging is optional.
 sys.exit(rc)
