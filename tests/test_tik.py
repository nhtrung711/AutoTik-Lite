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
            queue=self.queue(host)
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


if __name__=='__main__':
    unittest.main()
