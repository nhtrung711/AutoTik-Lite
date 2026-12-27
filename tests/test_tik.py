"""Offline checks for Northflank. Run with the server dependencies."""
import os
import unittest
from unittest.mock import Mock, patch
import tik


def response(data=None, status=200):
    return Mock(status_code=status, ok=status < 400, headers={}, text='data-delivery="on"',
                json=Mock(return_value=data or {}))


class TestTik(unittest.TestCase):
    def queue(self, site, kinds=''):
        with patch.dict(os.environ, {'AUTOTIK_SITE':site, 'AUTOTIK_KINDS':kinds}):
            return list(tik.jobs(tik.load_config()))

    def test_mapping(self):
        for host in ['tikfollowers.com','tikfames.com']:
            queue=self.queue(host,"1,2,3")
            self.assertEqual([j['service'] for j in queue],['follow','likes','views'])
            for job in queue:
                client=tik.Client(job,None)
                client.http=Mock()
                client.http.get.return_value=response()
                client.http.request.side_effect=[response({'token':'fixture'}),
                    response({'search_id':'fixture'}),response({'status':'success'})]
                self.assertEqual(client.process()['status'],'success')
                for call in client.http.request.call_args_list:
                    self.assertTrue(call.args[1].startswith('https://'+host+'/'))
                payload=client.http.request.call_args.kwargs['json']
                self.assertEqual(payload['type'],dict(follow='followers',likes='like',views='video_views')[job['service']])
        self.assertEqual(len(self.queue('tikfames.com','followers,likes,views,shares,favorites,comments')),6)

    def test_invalid(self):
        for site in ['', 'other.test']:
            with self.assertRaises(ValueError):
                self.queue(site)

    def test_hold(self):
        for stage in range(4):
            client=tik.Client(self.queue('tikfames.com')[0],None)
            client.http=Mock()
            replies=[response(), response({'token':'fixture'}),response({'search_id':'fixture'}),response()]
            replies[stage]=response({'code':'human_check'},200 if stage else 403)
            client.http.get.return_value=replies[0]
            client.http.request.side_effect=replies[1:]
            with self.assertRaises(tik.VerificationRequired):
                client.process()
            self.assertEqual(client.http.request.call_count,stage)

    def test_cooldown(self):
        self.assertGreaterEqual(tik.delay_for({'code':'cooldown','retry_in':1200}),1200)
        self.assertGreaterEqual(tik.delay_for({'status':'success'}),900)


    def test_cli(self):
        args,jobs,server=tik.options(['--kind','all','--rounds','3','@abc',
                                     'https://www.tiktok.com/@abc/video/1234567890123456789?x=1'])
        self.assertFalse(server)
        self.assertEqual(args.rounds,3)
        self.assertEqual(len(jobs),12)
        self.assertEqual(jobs[0]['target'],'abc')
        self.assertNotIn('?',jobs[-1]['target'])
        self.assertEqual(len(tik.parse_feature_choices('1,likes,2,3')),3)

    def test_list(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as d:
            f=Path(d)/'accounts'
            f.write_text('@abc # comment\nabc\n@other\n',encoding='utf8')
            with patch.object(tik,'DEFAULT_LIST_PATH',f):
                args,jobs,server=tik.options(['--list','--site','tikfames','--once'])
            self.assertEqual([j['target'] for j in jobs],['abc','other'])
            self.assertTrue(args.once)

    def test_interactive(self):
        import io
        with patch('builtins.input',side_effect=['1,2','1','alice','https://www.tiktok.com/@alice/video/1234567890123456789','2','3']), \
             patch.object(tik,'animate_loading'),patch.object(tik,'probe_sites',return_value={}), \
             patch.object(tik,'precheck_delivery',return_value={}),patch('sys.stdout',io.StringIO()):
            args,jobs,server=tik.options(['--interactive'])
        self.assertEqual(args.rounds,3)
        self.assertFalse(server)
        self.assertEqual([j['key'] for j in jobs],['tikfollowers.com/follow','tikfollowers.com/likes'])

    def test_short_link(self):
        with patch.object(tik,'http_session') as session:
            r=session.return_value.__enter__.return_value.get.return_value
            r.is_redirect=True
            r.headers={'Location':'https://www.tiktok.com/@demo/video/1234567890123456789?x=y'}
            self.assertTrue(tik.resolve_short_url('https://vm.tiktok.com/abc').endswith('6789'))
            r.headers={'Location':'https://other.invalid/'}
            with self.assertRaises(ValueError):
                tik.resolve_short_url('https://vt.tiktok.com/abc')

    def test_delivery(self):
        with patch('builtins.print'):
            for state in ('off','soon','verification'):
                self.assertFalse(tik.report_delivery({('tikfames','views'):state}))
            self.assertTrue(tik.report_delivery({('tikfames','views'):'on'}))

    def test_worker_stats(self):
        import io
        c=tik.Client(self.queue('tikfollowers.com')[0],None)
        stop=Mock()
        stop.is_set.return_value=False
        stop.wait.return_value=False
        stats,states={},{}
        with patch.object(tik,'get_baseline',return_value=100),patch.object(tik,'fetch_tiktok_stats',return_value=105),patch('sys.stdout',io.StringIO()) as output:
            tik.worker(c,1,False,stop,stats,states,lambda _: {'status':'success','delivery':{'amount':10}})
            row=next(iter(states.values()))
            self.assertEqual((row['thuc'],row['total'],row['lan']),(5,10,1))
            tik.render_dashboard('FOLLOWERS',stats,states)
            self.assertIn('TIKTOK AUTO RUNNER',output.getvalue())

    def test_once_and_restart(self):
        import asyncio
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as tmp,patch.object(tik,'get_baseline',return_value=10), \
             patch.object(tik,'check_delivery',return_value='on'),patch.object(tik.random,'uniform',return_value=0), \
             patch.object(tik.Client,'process',return_value={'code':'cooldown','retry_in':1200}) as call:
            for i in range(2):
                states=asyncio.run(tik.run(self.queue('tikfames.com','1,2,3'),None,None,Path(tmp),True))
                self.assertEqual(len(states),3)
            self.assertEqual(call.call_count,3)

    def test_block(self):
        c=tik.Client(self.queue('tikfollowers.com')[0],None)
        states={}
        attempt=Mock(side_effect=tik.VerificationRequired())
        with patch.object(tik,'get_baseline',return_value=None):
            tik.worker(c,0,False,tik.threading.Event(),{},states,attempt)
        attempt.assert_called_once()
        self.assertEqual(next(iter(states.values()))['status'],'Cần xác minh')


    def test_redis_lease(self):
        import asyncio
        from unittest.mock import AsyncMock
        async def check():
            schedule=AsyncMock()
            schedule.reserve.return_value=(0,("key","owner"))
            clock=tik.JobClock(None,schedule)
            job=self.queue("tikfames.com","follow")[0]
            client=Mock(job=job)
            client.process.return_value={"code":"cooldown","retry_in":1200}
            await asyncio.to_thread(clock.attempt,client)
            again=await asyncio.to_thread(clock.attempt,client)
            self.assertEqual(again["code"],"cooldown")
            self.assertGreaterEqual(again["retry_in"],1200)
            client.process.assert_called_once()
            schedule.reserve.assert_awaited_once()
            schedule.cooldown.assert_awaited_once()
        asyncio.run(check())

    def test_tikwm_fields(self):
        with patch.object(tik,"http_session") as session,patch.object(tik.time,"sleep"):
            api=session.return_value.__enter__.return_value.get.return_value
            for feat in tik.FEATURES.values():
                kind=feat["kind"]
                key=tik.KIND_TO_SEARCH_STAT[kind]
                api.json.return_value={"data":{key:10, "stats":{"followerCount":20}}}
                count=tik.fetch_tiktok_stats("fixture",kind,feat["is_video"],force=True)
                self.assertEqual(count,10 if feat["is_video"] else 20)

    def test_server_config(self):
        for host in ("tikfollowers.com","tikfames.com"):
            with patch.dict(os.environ,{"AUTOTIK_SITE":host,"AUTOTIK_KINDS":"all"}),patch("builtins.input",side_effect=AssertionError):
                args,queue,server=tik.options([])
                self.assertTrue(server)
                self.assertEqual(len(queue),6)
                self.assertTrue(all(j["key"].startswith(host+"/") for j in queue))


if __name__=='__main__':
    unittest.main()
