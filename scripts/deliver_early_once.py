import sys, os, pathlib, requests
from datetime import datetime
from zoneinfo import ZoneInfo
def send(text, path, label):
    if datetime.now(ZoneInfo('America/New_York')).date().isoformat() != '2026-12-22' or os.environ['GITHUB_RUN_ATTEMPT'] != '1':
        raise RuntimeError('Expired one-off delivery')
    token, chat = [os.environ[k].strip() for k in ('TELEGRAM_BOT_TOKEN','TELEGRAM_CHAT_ID')]
    assert token and chat and text.strip() and len(text.encode('utf-16-le')) < 8000 and path.stat().st_size > 0
    for method in ('sendMessage','sendDocument'):
        payload = {'chat_id':chat}
        files = None
        if method == 'sendMessage':
            payload['text'] = text
        else:
            payload['caption'] = label
            files = {'document':(path.name,path.read_bytes(),'text/csv')}
        try:
            response = requests.post('https://api.telegram.org/bot'+token+'/'+method,data=payload,files=files,timeout=60)
            data = response.json()
        except Exception:
            raise RuntimeError('No confirmed response, check delivery before retry') from None
        if not (response.ok and data.get('ok') and data['result'].get('message_id')):
            raise RuntimeError(f'{method} failed HTTP {response.status_code}')
        print(method, 'accepted by Telegram', flush=True)

import json
folder = pathlib.Path('artifacts/early_session/final')
meta = json.loads(next(folder.glob('run_meta*.json')).read_text())
assert meta['merge_ready'] and meta['found_shard_count']==8 and meta['result_count']>0
text = pathlib.Path(meta['summary_path']).read_text()
print(meta['result_count'], meta['csv_row_count'], text, flush=True)
send('미국 12/22 장 초반 수동 스캔 · 장중 수치 변동 가능\n'+text,pathlib.Path(meta['csv_path']),'12/22 미국 장 초반 • 장중 미확정 CSV')
