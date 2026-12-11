"""Deterministic AI gateway for isolated browser acceptance only."""
from __future__ import annotations

import json
import os
from pathlib import Path














class BrowserAcceptanceGateway:
    enabled = True

    def chat(self, messages, **_kwargs):
        value = json.loads(messages[1]["content"])
        if value.get('contract_version') == 'm8-descriptive-report/1.2.0' and 'candidate' in value:
            candidate=value['candidate']
            return json.dumps({
                'claim_decisions':[{'index':i,'decision':'supported','reason_code':'SUPPORTED_FIXTURE'} for i,_ in enumerate(candidate['claims'])],
                'summary_decisions':[{'index':i,'decision':'supported','reason_code':'SUPPORTED_FIXTURE'} for i,_ in enumerate(candidate['summary'])]},ensure_ascii=False)
        if value.get('contract_version') == 'm8-descriptive-report/1.2.0':
            claims=[]
            for basis in value.get('bases',[]):
                limitation=list(basis.get('limitations') or ['Синтетическое основание; не содержательная приёмка.'])
                claims.append({'kind':'observation','skill_ids':[basis['skill_id']],
                    'basis_refs':[basis['ref']], 'text':str(basis.get('rationale') or 'Наблюдаемое действие сохранено в результате.'),
                    'limitations':limitation,'context_refs':[]})
                if basis.get('fragments'):
                    claims.append({'kind':'quote','skill_ids':[basis['skill_id']],
                        'basis_refs':[basis['ref']],'text':basis['fragments'][0]['quote'],
                        'limitations':limitation,'context_refs':[]})
            return json.dumps({'summary':[x['text'] for x in claims if x['kind']=='observation'][:4],
                               'claims':claims},ensure_ascii=False)
        raise ValueError('TEST_GATEWAY_CONTRACT_UNSUPPORTED')


def enabled() -> bool:
    import os
    if os.getenv("AGENT4K_BROWSER_TEST_GATEWAY") != "1":
        return False
    if (os.getenv("AGENT4K_ISOLATED_STAND") != "1"
            or not os.getenv("DB_NAME", "").startswith("product4k_pytest_")
            or os.getenv("DB_HOST") not in ("127.0.0.1", "localhost")
            or not os.getenv("AGENT4K_STAND_MARKER", "").startswith("stand-10.2:")):
        raise ValueError("TEST_GATEWAY_REQUIRES_OWNED_ISOLATED_STAND")
    return True
