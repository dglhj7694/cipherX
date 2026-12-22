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

from scripts.market_clock import last_close
assert str(last_close(datetime.now(ZoneInfo('America/New_York')))) == '2026-12-21'
folder = pathlib.Path('verified')
text = next(folder.glob('trend_turn_summary*.txt')).read_text()
brief = next(pathlib.Path('brief').glob('market_daily_briefing_core*.txt')).read_text()
assert '2026.12.21 미국장 마감' in brief and '2026-12-21' in text
indexes = [line for line in brief.splitlines() if line.startswith(('- NASDAQ100 (QQQ)', '- S&P500 (SPY)', '- DOW (DIA)', '- RUSSELL2000 (IWM)'))]
send('한국 12/22 아침 기준 · 미국 12/21 종가 복기\n개장 전 기준 자료입니다. 금일 장중 변동은 반영하지 않았습니다.\n'+'\n'.join(indexes[:4])+'\n\n'+text,next(folder.glob('scanner_full*.csv')),'미국 12/21 종가 • 기본 + 러셀 2000 통합 분석 CSV')
