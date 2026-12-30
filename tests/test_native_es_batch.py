"""Bounded native ES wire, reporting and dispatch regression checks; no service calls."""
import importlib.util,json,os,subprocess,sys,tarfile,tempfile,threading,time,types,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('epic_es_batch',ROOT/'pilot/native-canary/es_batch.py')
b=importlib.util.module_from_spec(spec);spec.loader.exec_module(b)
sys.path.insert(0,str(ROOT/'swf_epicprod/payload/es'))
import es_harness as h

def ids(first=1,n=250):return [f'41299-6010000-12345-{i}-1' for i in range(first,first+n)]
def wire(ranges):return b.RESULT_PREFIX+json.dumps({'ids':ranges,'output':'/work/unit.json','wall':120})

class NativeBatchTests(unittest.TestCase):
 def setUp(self):self.env=patch.dict(os.environ,{'EPICPROD_SWITCH_ES_BATCH_CHANNEL':'1'});self.env.start()
 def tearDown(self):self.env.stop()
 def test_one_message_retains_every_owned_range(self):
  result=b.decode_result(wire(ids()),6010000)
  self.assertEqual(result['ids'],ids());self.assertEqual(result['id'],ids()[0])
  for bad in [ids()+ids()[:1],ids()[:-1]+['41299-99-12345-250-1'],ids()[:2]+ids(4,2)]:
   with self.assertRaises(ValueError):b.decode_result(wire(bad),6010000)
 def test_ten_event_ranges_decode_and_count_events(self):
  tens=[f'41431-6010000-12345-{i}-1' for i in range(951,1051,10)]
  result=b.decode_result(b.RESULT_PREFIX+json.dumps({'ids':tens,'output':'/w/unit.json','wall':1,'events':100}),6010000)
  self.assertEqual(result['ids'],tens);self.assertEqual(result['events'],100)
  self.assertEqual(b.decode_result(wire(ids()),6010000)['events'],250)
  for bad in [tens[:2]+tens[3:],[tens[1],tens[0]],tens[:1]+tens[:1]]:
   with self.assertRaises(ValueError):b.decode_result(b.RESULT_PREFIX+json.dumps({'ids':bad,'output':'/w/u.json'}),6010000)
  e=types.SimpleNamespace(job=types.SimpleNamespace(nevents=0));e.get_job=lambda:e.job
  e.update_events=lambda body:{'Returns':[True]*len(json.loads(body['eventRanges'])[0]['eventRanges'])+[False]}
  b.update_finished(e,[result],'r.tar',1,{},1);self.assertEqual(e.job.nevents,100)
 def test_post_finished_counts_events_of_taken_ranges(self):
  tens=[f'41431-6010000-12345-{i}-1' for i in range(1,41,10)]
  e=types.SimpleNamespace(job=types.SimpleNamespace(nevents=0));e.get_job=lambda:e.job
  with patch.object(b,'_server',return_value={'Returns':[True,True,False,True,False]}):
   b.post_finished(e,[{'id':tens[0],'ids':tens,'events':40}])
  self.assertEqual(e.job.nevents,30)
  with patch.object(b,'_server',return_value={'Returns':[True]}):
   with self.assertRaises(RuntimeError):b.post_finished(e,[{'id':tens[0],'ids':tens,'events':40}])
 def test_prefetch_holds_events_not_ranges(self):
  served=[0]
  def server(endpoint,body):
   n=body['n_ranges'];first=served[0];served[0]+=n
   return [{'eventRangeID':f'41431-6010000-1-{10*(first+i)+1}-1','startEvent':10*(first+i),'lastEvent':10*(first+i)+9} for i in range(n)] if first<5000 else []
  job=types.SimpleNamespace(jobid=6010000,jobsetid=6010001,taskid=41431);stop=threading.Event()
  with patch.object(b,'_server',side_effect=server):
   p=b.Prefetch(job,20000,stop);time.sleep(0.5)
   with p.cond:self.assertLessEqual(p.held,20000);self.assertGreaterEqual(p.held,10000);self.assertEqual(p.held,10*len(p.ranges))
   got=p.take(100)
   with p.cond:self.assertEqual(p.held,10*len(p.ranges))
   stop.set()
  self.assertEqual(len(got),100)
  with patch.dict(os.environ,{'EPICPROD_ES_PREFETCH_EVENTS':'200000'}):self.assertEqual(b.prefetch_size(),200000)
  with patch.dict(os.environ,{'EPICPROD_ES_PREFETCH_RANGES':'150000'}):self.assertEqual(b.prefetch_size(),150000)
 def test_prefetch_hands_ranges_in_event_order(self):
  import random
  served=[0]
  def server(endpoint,body):
   n=body['n_ranges'];first=served[0];served[0]+=n
   got=[{'eventRangeID':f'41431-6010000-1-{10*(first+i)+1}-1','LFN':'f','startEvent':10*(first+i)+1,'lastEvent':10*(first+i)+10} for i in range(n)] if first<5000 else []
   random.Random(first).shuffle(got);return got
  job=types.SimpleNamespace(jobid=6010000,jobsetid=6010001,taskid=41431);stop=threading.Event()
  with patch.object(b,'_server',side_effect=server):
   p=b.Prefetch(job,20000,stop);time.sleep(0.5)
   got=p.take(512)
   with p.cond:self.assertEqual(p.held,10*len(p.ranges))
   stop.set()
  self.assertEqual([r['startEvent'] for r in got],[10*i+1 for i in range(512)])
 def test_config_provider_override_uses_explicit_safe_interval(self):
  with patch.dict(os.environ,{'EPICPROD_ES_STAGEOUT_GAP':'300'}):self.assertEqual(b.stageout_gap(),300)
  with patch.dict(os.environ,{'EPICPROD_ES_STAGEOUT_GAP':'60'}):
   with self.assertRaises(ValueError):b.stageout_gap()
  with patch.dict(os.environ,{'EPICPROD_ES_STAGEOUT_GAP':''}):self.assertEqual(b.stageout_gap(),601)
 def test_bounded_requests_and_legacy_default(self):
  self.assertEqual(b.request_count('Ready for events: 256'),256)
  self.assertEqual(b.request_count(f'Ready for events: {h.REQUEST_RANGES}'),h.REQUEST_RANGES)
  for s in ['Ready for events: 0','Ready for events: 513']:
   with self.assertRaises(ValueError):b.request_count(s)
  with patch.dict(os.environ,{'EPICPROD_SWITCH_ES_BATCH_CHANNEL':'0'}):self.assertEqual(b.request_count('Ready for events'),1)
 def test_bulk_updates_preserve_all_ids_and_bound_request_size(self):
  class Executor:
   def __init__(self):self.calls=[];self.job=types.SimpleNamespace(nevents=0)
   def get_job(self):return self.job
   def update_events(self,body):
    ranges=json.loads(body['eventRanges'])[0]['eventRanges'];self.calls.extend([ranges]);return {'Returns':[True]*len(ranges)}
  e=Executor();messages=[{'id':ids(i*250+1)[0],'ids':ids(i*250+1)} for i in range(250)]
  b.update_finished(e,messages,'report.tar',100,{'adler32':'12345678'},1)
  self.assertEqual(e.job.nevents,62500);self.assertEqual(len(e.calls),7)
  actual=[r['eventRangeID'] for batch in e.calls for r in batch]
  self.assertEqual(len(set(actual)),62500);self.assertEqual(actual,ids(1,62500))
  self.assertTrue(all(len(batch)<=10000 for batch in e.calls))
 def test_rejected_batch_does_not_advance_pilot_count(self):
  e=types.SimpleNamespace(job=types.SimpleNamespace(nevents=0));e.get_job=lambda:e.job;e.update_events=lambda _: {'Returns':[False]}
  with self.assertRaises(RuntimeError):b.update_finished(e,[{'id':ids()[0]}],'r.tar',1,{},1)
  self.assertEqual(e.job.nevents,0)
 def test_duplicate_event_receipts_are_packed_once_per_unit(self):
  with tempfile.TemporaryDirectory() as d:
   old=os.getcwd();os.chdir(d)
   try:
    Path('one.json').write_text('{}');Path('two.json').write_text('{}')
    messages=[{'id':rid,'output':str(Path('one.json').resolve())} for rid in ids()]
    messages += [{'id':rid,'output':str(Path('two.json').resolve())} for rid in ids(251)]
    kept,archive=b.pack_reports(messages)
    self.assertEqual(len(kept),500);self.assertEqual(messages,[])
    with tarfile.open(archive) as f:self.assertEqual(len(f.getmembers()),2)
   finally:os.chdir(old)
 def test_a_report_whose_record_is_gone_is_still_reported(self):
  # The harness removes a unit's record once its file is registered; the
  # report was dropped after four passes and the server gave the range out again.
  with tempfile.TemporaryDirectory() as d:
   old=os.getcwd();os.chdir(d)
   try:
    Path('one.json').write_text('{}')
    messages=[{'id':'r1','output':str(Path('one.json').resolve())},{'id':'r2','output':os.path.join(d,'gone','unit.json')}]
    kept,archive=b.pack_reports(messages)
    self.assertEqual({m['id'] for m in kept},{'r1','r2'});self.assertEqual(messages,[])
    with tarfile.open(archive) as f:self.assertEqual(len(f.getmembers()),1)
   finally:os.chdir(old)
 def test_reports_go_to_the_server_as_they_come_unless_turned_off(self):
  for value,expected in ((None,True),('1',True),('0',False)):
   env={'EPICPROD_SWITCH_ES_BATCH_CHANNEL':'1',**({'EPICPROD_ES_REPORT_AT_ONCE':value} if value else {})}
   with patch.dict(os.environ,env):
    if value is None:os.environ.pop('EPICPROD_ES_REPORT_AT_ONCE',None)
    self.assertEqual(b.report_at_once(),expected)
 def test_payload_retains_all_ranges_in_one_received_batch(self):
  responses=[json.dumps([{'eventRangeID':rid} for rid in ids(1,256)]).encode(),b'No more events'];sent=[]
  class Socket:
   def send_raw(self,message):sent.append(message)
   def try_recv_raw(self):r=responses.pop(0);return len(r),r
  with patch.dict(sys.modules,{'yampl':types.SimpleNamespace(ClientSocket=lambda *args:Socket())}):feed=h.ChannelFeed('offline')
  self.assertEqual([feed.ask()['eventRangeID'] for _ in range(256)],ids(1,256))
  self.assertEqual(len(sent),1);self.assertEqual(sent[0],f'Ready for events: {h.REQUEST_RANGES}'.encode());self.assertIsNone(feed.ask())
  stats=feed.stats();self.assertEqual((stats['requests'],stats['ranges']),(1,256));self.assertIsNotNone(stats['answer_s_median'])
 def test_fragmented_full_buffer_refills_in_one_bounded_batch(self):
  class Feed:
   exhausted=False
   def __init__(self):self.n=0
   def ask(self):
    self.n+=1;n=self.n;e=2*n-1 if n<=32 else 2*(n-32) if n<=64 else n
    return {'eventRangeID':str(e),'startEvent':e,'lastEvent':e,'LFN':'f'}
  feed=Feed();pool=h.Pool(feed,lookahead=32,demand_batch=256)
  try:
   stop=time.monotonic()+2
   while len(pool)<32 and time.monotonic()<stop:time.sleep(.01)
   self.assertEqual(pool.take_unit(250,min_events=16),[])
   pool.want();stop=time.monotonic()+2
   while len(pool)<64 and time.monotonic()<stop:time.sleep(.01)
   self.assertEqual(len(pool),64);self.assertEqual(feed.n,64)
   self.assertEqual(len(pool.take_unit(250,min_events=16)),64)
  finally:feed.exhausted=True;pool.wanted.set();pool.thread.join(1)
 def test_fair_dispatch_does_not_starve_higher_numbered_cores(self):
  class Slot:
   def __init__(self,i):self.index=i;self.idle_since=0;self.given=0;self.unit=None
   def free(self):return True
   def give(self,spec):self.given+=1;self.idle_since=tick+1
  class Pool:
   def __init__(self):self.left=0;self.event=0
   def take_unit(self,*args,**kwargs):
    if not self.left:return []
    self.left-=1;self.event+=1;return [{'eventRangeID':str(self.event),'startEvent':self.event,'lastEvent':self.event,'LFN':'f'}]
   def want(self):pass
  pool=Pool();slots=[Slot(i) for i in range(128)]
  for tick in range(16):
   pool.left=16;h.dispatch_available(slots,pool,250,16,'','row','steer','sample',fair=True)
  self.assertEqual([s.given for s in slots],[2]*128)

if __name__=='__main__':unittest.main()


class KillSignalTest(unittest.TestCase):
    """The pilot's kill signal reaches the harness under it, and only one
    that handles it (es_batch.stop_harness)."""

    def payload(self, folder, body):
        harness = Path(folder) / 'es' / 'es_harness.py'
        harness.parent.mkdir(exist_ok=True)
        harness.write_text(body)
        # as the pilot starts it: a shell above the payload
        process = subprocess.Popen(f'{sys.executable} {harness} {folder}/up; true', shell=True)
        self.addCleanup(process.wait)
        while not os.path.exists(folder + '/up'):
            time.sleep(.02)
        os.remove(folder + '/up')
        return process

    def test_the_harness_that_handles_it_ends_and_no_other_is_signalled(self):
        up = 'import signal, sys, time\n{0}open(sys.argv[1], "w").close()\ntime.sleep({1})\n'
        with tempfile.TemporaryDirectory() as folder:
            handles = self.payload(folder, up.format('signal.signal(15, lambda *a: sys.exit(0))\n', 30))
            self.assertEqual(len(b._harnesses(os.getpid())), 1)
            b.stop_harness()
            self.assertEqual(handles.wait(5), 0)
            self.payload(folder, up.format('', 1))
            self.assertEqual(b._harnesses(os.getpid()), [])


class SiteBucketInputTest(unittest.TestCase):
    """Google: a job's input fetched from the cluster's bucket into the pod
    and linked into the job, checked against the catalog's size and adler32."""

    def _answer(self, data):
        import io

        class Answer(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): return False
        return lambda req, timeout=None: Answer(data)

    def test_fetch_checks_size_and_adler32(self):
        import zlib
        data = b'evgen' * 1000
        good = f'{zlib.adler32(data):08x}'
        with tempfile.TemporaryDirectory() as cache, patch.dict(os.environ, {'EPICPROD_SITE_INPUT_GCS': 'bkt/esinput'}):
            path = b.fetch_site_staged('f.root', len(data), good, cache, opener=self._answer(data), token='t')
            self.assertEqual(Path(path).read_bytes(), data)
            with self.assertRaises(RuntimeError):
                b.fetch_site_staged('g.root', len(data), '00000001', cache, opener=self._answer(data), token='t')
            self.assertFalse(os.path.exists(os.path.join(cache, 'g.root')))
            self.assertFalse(os.path.exists(os.path.join(cache, 'g.root.part')))

    def test_link_falls_back_to_transfer_without_a_copy(self):
        fspec = types.SimpleNamespace(lfn='x.root', filesize=10, checksum={'adler32': '0'}, turl=None,
                                      status=None, status_code=None)
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {'EPICPROD_SITE_INPUT_GCS': 'bkt'}), \
                patch.object(b, 'fetch_site_staged', side_effect=RuntimeError('404')):
            self.assertEqual(b.link_site_staged([fspec], work), [fspec])
            self.assertIsNone(fspec.status)

    def test_link_uses_the_fetched_copy(self):
        fspec = types.SimpleNamespace(lfn='/EVGEN/a/x.root', filesize=5, checksum={'adler32': 'x'}, turl=None,
                                      status=None, status_code=None)
        with tempfile.TemporaryDirectory() as work, tempfile.TemporaryDirectory() as cache:
            copy = os.path.join(cache, 'x.root'); Path(copy).write_bytes(b'12345')
            with patch.dict(os.environ, {'EPICPROD_SITE_INPUT_GCS': 'bkt', 'EPICPROD_SITE_INPUT_CACHE': cache}), \
                    patch.object(b, 'fetch_site_staged', return_value=copy):
                self.assertEqual(b.link_site_staged([fspec], work), [])
            self.assertEqual(os.readlink(os.path.join(work, 'x.root')), copy)
            self.assertEqual(fspec.status, 'transferred')
