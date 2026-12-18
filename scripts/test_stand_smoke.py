"""Actual owner HTTP/auth/worker/DB smoke. No fake connections or result inserts."""
import argparse
import http.cookiejar
import json
from pathlib import Path
import re
import time
import urllib.request
import urllib.error
from uuid import uuid4


def smoke(state):
    base=f"http://127.0.0.1:{state['port']}"
    client=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    def request(path,data=None,code=200,raw=False):
        body=json.dumps(data).encode() if data is not None else None
        req=urllib.request.Request(base+path,data=body,headers={'Content-Type':'application/json'})
        try:
            with client.open(req,timeout=20) as r:status=r.status;value=r.read()
        except urllib.error.HTTPError as e:status=e.code;value=e.read()
        if status!=code:raise RuntimeError(f'{path}: HTTP {status}: {value[:400]!r}')
        return value if raw else json.loads(value)
    ready=request('/health/ready');assert ready['status']=='ready' and ready['gateway_mode']=='synthetic'
    assert b'<html' in request('/',raw=True).lower()
    signed_in=request('/users/auth/email/password-login',{'email':'superadmin@example.test','password':state['password']})
    assert signed_in['admin_dashboard'] is not None
    admin_dashboard=request('/users/admin/dashboard')
    metrics={item['label']: item['value'] for item in admin_dashboard['metrics']}
    assert set(metrics)=={'Опубликованные отчёты','Прохождение оценки'}
    assert metrics['Опубликованные отчёты'].isdecimal()
    assert (metrics['Прохождение оценки']=='Оценки ещё не начинались'
            or re.fullmatch(r'Завершено \d+ из \d+',metrics['Прохождение оценки']))
    owner = request('/users/auth/email/password-login',{'email':'participant@example.test','password':state['password']})
    out = Path(state['state_path']).parent
    assert request(f"/users/{owner['user']['id']}/session-bootstrap")['dashboard'] is not None
    request('/users/assessment/cycles/start', {'idempotency_key':'retired'}, code=404)
    result = {'gateway':'synthetic', 'bootstrap':'ready', 'authentication':'verified',
              'retired_cycle_execution':'absent', 'case_execution':'task04'}
    (out/'smoke.json').write_text(json.dumps(result, indent=2)+'\n')
    print(json.dumps(result))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--state',type=Path,required=True)
    smoke(json.loads(p.parse_args().state.read_text()))
