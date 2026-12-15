import importlib.util
from pathlib import Path
from unittest.mock import patch

from test_server import QueueFixture, server


spec = importlib.util.spec_from_file_location('previews', Path(__file__).parents[1] / 'image/previews.py')
previews = importlib.util.module_from_spec(spec)
spec.loader.exec_module(previews)


class PreviewTests(QueueFixture):
    def setUp(self):
        super().setUp()
        self.sync = previews.Previews(self.lab)
        self.sha = 'a' * 40
        self.pr = {'state': 'open', 'base': {'ref': 'main'}, 'number': 100,
                   'head': {'repo': {'full_name': previews.REPO}, 'sha': self.sha},
                   'labels': [{'name': 'android-lab'}]}
        bot = {'login': 'github-actions[bot]'}
        self.release = {'draft': False, 'prerelease': True, 'author': bot, 'tag_name': 'pr-100',
                        'target_commitish': self.sha,
                        'assets': [{'name': 'camereon-pr100-70.apk', 'uploader': bot,
                                    'digest': 'sha256:' + '1' * 64, 'size': 200}]}

    def test_only_matching_release_and_labeled_same_repo_pr(self):
        self.assertFalse(previews.eligible(dict(self.pr, labels=[])))
        self.assertFalse(previews.eligible(dict(self.pr, state='closed')))
        self.assertFalse(previews.eligible(dict(self.pr, head={'repo': None})))
        self.assertFalse(previews.eligible(dict(self.pr, head={'repo': {'full_name': 'fork/app'}})))
        self.assertIsNone(previews.asset_for(self.release, '100', 'b' * 40))
        self.assertIsNone(previews.asset_for(self.release, '101', self.sha))
        self.release['author'] = {'login': 'someone'}
        self.assertIsNone(previews.asset_for(self.release, '100', self.sha))

    def poll(self, current):
        camera = self.upload((Path(__file__).parents[1] / 'image/camera.png').read_bytes())
        with patch.object(previews, 'api', side_effect=[[self.pr], self.release, current]), \
             patch.object(previews, 'download', side_effect=[self.payload['apk'], camera]):
            self.sync.poll()

    def test_recheck_label_after_download(self):
        self.poll(dict(self.pr, labels=[]))
        self.assertFalse(self.lab.snapshot()['jobs'])

    def test_lease_and_redeployment(self):
        self.lab.reserve('member')
        self.poll(self.pr)
        self.assertFalse(self.lab.snapshot()['jobs'])
        self.lab.release('member')
        self.lab.step()
        self.poll(self.pr)
        self.lab.step()
        self.poll(self.pr)
        self.assertEqual(len(self.lab.snapshot()['jobs']), 1)
        with self.assertRaises(server.Problem):
            self.lab.reserve('member', 'b' * 40)
        self.lab.reserve('member', self.sha)
        self.assertFalse(self.sync.request('100', self.sha))
        self.lab.release('member')
        self.lab.step()
        self.assertFalse(self.sync.request('100', 'b' * 40))
        self.assertTrue(self.sync.request('100', self.sha))
        self.assertTrue(self.sync.wake.is_set())
