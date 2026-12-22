"""Reconcile the existing Android Lab policy, never an account-wide or shared policy."""

from http.client import HTTPSConnection
import json
from pathlib import Path
import re
from uuid import UUID


def reconcile(target, api):
    app_id = str(UUID(target['application']))
    policy_id = str(UUID(target['policy']))
    app = api(f'apps/{app_id}')
    if (app['id'] != app_id or app['domain'] != target['domain'] or app['aud'] != target['audience']
            or app['type'] != 'self_hosted' or [p['id'] for p in app['policies']] != [policy_id]):
        raise ValueError('Unexpected Access application or policy assignments')

    org = target['github']
    provider = str(UUID(org['identity_provider_id']))
    if (set(org) != {'identity_provider_id', 'id', 'name'} or not org['id'].isdigit()
            or not org['name'] or (app.get('allowed_idps') and provider not in app['allowed_idps'])):
        raise ValueError('Invalid GitHub organization or login method')
    method = [{'login_method': {'id': provider}}]
    member = {'github-organization': org}
    required = [member]
    country = target['country']
    if country is not None:
        if not re.fullmatch('[A-Z]{2}', country):
            raise ValueError('Invalid country')
        required.append({'geo': {'country_code': country}})

    path = f'policies/{policy_id}'
    policy = api(path)
    if (policy['id'] != policy_id or policy['app_count'] != 1 or not policy['reusable']
            or policy['decision'] != 'allow' or policy['include'] != method or policy['exclude']
            or [r for r in policy['require'] if set(r) != {'geo'}] != [member]
            or any(set(r['geo']) != {'country_code'} for r in policy['require'] if 'geo' in r)
            or any(policy.get(k) for k in ('approval_required', 'purpose_justification_required',
                                          'isolation_required', 'mfa_config', 'approval_groups'))):
        raise ValueError('Shared policy or unexpected authorization rules. Review before editing.')

    def matches(current):
        return (current['id'] == policy_id and current['decision'] == 'allow'
                and current['include'] == method and current['exclude'] == []
                and len(current['require']) == len(required)
                and all(rule in current['require'] for rule in required))

    changed = not matches(policy)
    if changed:
        # Manage only country restrictions. Never strip other security conditions.
        body = {k: policy[k] for k in ('name', 'decision', 'include', 'exclude',
                                      'session_duration', 'connection_rules') if k in policy}
        body['require'] = required
        api(path, body)

    attached = api(f'apps/{app_id}/policies')
    if len(attached) != 1 or not matches(attached[0]):
        raise ValueError('Could not verify the applied Access policy')
    print('Android Lab GitHub access verified', '(updated)' if changed else '(unchanged)')


def client(credentials):
    account = (credentials / 'account').read_text().strip()
    token = (credentials / 'token').read_text().strip()
    if not re.fullmatch('[0-9a-f]{32}', account) or not re.fullmatch('[!-~]+', token):
        raise ValueError('Invalid Cloudflare credentials')

    def api(path, body=None):
        conn = HTTPSConnection('api.cloudflare.com', timeout=20)
        try:
            conn.request('GET' if body is None else 'PUT',
                         f'/client/v4/accounts/{account}/access/{path}',
                         headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
                         body=None if body is None else json.dumps(body).encode())
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError(f'Cloudflare API returned HTTP {response.status}')
            result = json.load(response)
        finally:
            conn.close()
        if not result['success']:
            raise RuntimeError('Cloudflare API request failed')
        return result['result']
    return api


if __name__ == '__main__':
    reconcile(json.loads(Path(__file__).with_name('policy.json').read_text()), client(Path('/credentials')))
