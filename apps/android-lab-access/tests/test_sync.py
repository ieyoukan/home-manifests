from copy import deepcopy
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sync import reconcile


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.target = json.loads((ROOT / 'policy.json').read_text())
        self.app = {
            'id': self.target['application'], 'domain': 'android.youkan.uk',
            'aud': self.target['audience'], 'type': 'self_hosted',
            'policies': [{'id': self.target['policy']}],
        }
        self.policy = {
            'id': self.target['policy'], 'decision': 'allow', 'name': 'camereon-dev',
            'include': [{'login_method': {'id': self.target['github']['identity_provider_id']}}],
            'require': [{'github-organization': deepcopy(self.target['github'])}], 'exclude': [],
            'reusable': True, 'app_count': 1, 'session_duration': '730h',
        }
        self.writes = []

    def api(self, path, body=None):
        if body is not None:
            self.assertEqual(path, 'policies/' + self.target['policy'])
            self.writes.append(body)
            self.policy.update(body)
        return deepcopy({
            'apps/' + self.app['id']: self.app,
            'policies/' + self.policy['id']: self.policy,
            'apps/' + self.app['id'] + '/policies': [self.policy],
        }[path])

    def test_org_only_and_idempotent(self):
        self.target['country'] = None
        self.assertEqual(self.target['github']['name'], 'camereon-dev')
        before = deepcopy(self.policy)
        self.policy['require'].insert(0, {'geo': {'country_code': 'JP'}})
        reconcile(self.target, self.api)
        reconcile(self.target, self.api)
        self.assertEqual(self.policy, before)
        self.assertEqual(len(self.writes), 1)

    def test_restore_country(self):
        self.target['country'] = 'JP'
        reconcile(self.target, self.api)
        self.assertEqual(self.policy['require'], [
            {'github-organization': self.target['github']}, {'geo': {'country_code': 'JP'}}])
        self.assertEqual(len(self.writes), 1)

    def test_shared_or_different_application(self):
        for change in ({'domain': 'elsewhere.example'}, {'aud': 'wrong'}, {'policies': []}):
            with self.subTest(change=change):
                original = self.app
                self.app = original | change
                with self.assertRaises(ValueError):
                    reconcile(self.target, self.api)
                self.app = original
        self.policy['app_count'] = 2
        with self.assertRaises(ValueError):
            reconcile(self.target, self.api)
        self.assertFalse(self.writes)

    def test_new_requirements_fail_closed(self):
        for extra in ({'email_domain': {'domain': 'example.org'}}, {'group': {'id': 'test'}},
                      {'geo': {'country_code': 'JP'}, 'group': {'id': 'test'}},
                      {'geo': {'country_code': 'JP', 'extra': True}}):
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                self.policy['require'] = [{'github-organization': self.target['github']}, extra]
                reconcile(self.target, self.api)
        self.policy['require'] = [{'github-organization': dict(self.target['github'], team='restricted')}]
        with self.assertRaises(ValueError):
            reconcile(self.target, self.api)
        self.assertFalse(self.writes)

    def test_readback_is_required(self):
        def stale(path, body=None):
            if path.endswith('/policies'):
                return []
            return self.api(path, body)
        with self.assertRaises(ValueError):
            reconcile(self.target, stale)
