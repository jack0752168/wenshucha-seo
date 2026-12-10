#!/usr/bin/env python3
"""Record verified Baidu Webmaster Search Performance totals by site and device."""
import argparse
import datetime as dt
import fcntl
import json
from pathlib import Path
import subprocess
import sys

STATE = Path(__file__).resolve().parents[1] / 'state/baidu-webmaster-performance.json'
SGT = dt.timezone(dt.timedelta(hours=8))
SITES = {'https://www.wenshucha.com/', 'https://tob.wenshucha.com/'}
DEVICES = {'pc': '電腦', 'mobile': '手機'}


def validate(reading, now):
    if reading.get('site') not in SITES or reading.get('device') not in DEVICES:
        raise ValueError('unverified site or device')
    if reading.get('source') != 'baidu_webmaster_ui' or not reading.get('evidence'):
        raise ValueError('official report evidence required')
    read_at = dt.datetime.fromisoformat(reading['observed_at'].replace('Z', '+00:00'))
    start, end = (dt.date.fromisoformat(reading[key]) for key in ('date_start', 'date_end'))
    if read_at.tzinfo is None or read_at > now + dt.timedelta(minutes=5):
        raise ValueError('invalid observation time')
    if not start <= end < read_at.astimezone(SGT).date():
        raise ValueError('report requires complete calendar dates')
    for field in ('impressions', 'clicks'):
        if type(reading.get(field)) is not int or reading[field] < 0:
            raise ValueError('invalid count')
    return {k: reading[k] for k in (
        'site', 'device', 'date_start', 'date_end', 'observed_at', 'impressions', 'clicks', 'source', 'evidence',
    )}


def load():
    return json.loads(STATE.read_text()) if STATE.is_file() else {}


def record(reading):
    reading = validate(reading, dt.datetime.now(SGT))
    key = f"{reading['site']} {reading['device']}"
    STATE.parent.mkdir(parents=True, exist_ok=True)
    with STATE.with_suffix('.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = load()
        if key in state:
            old = state[key]
            new_time = dt.datetime.fromisoformat(reading['observed_at'].replace('Z', '+00:00'))
            old_time = dt.datetime.fromisoformat(old['observed_at'].replace('Z', '+00:00'))
            if reading['date_end'] < old['date_end'] or new_time < old_time:
                raise ValueError('older reading cannot overwrite latest')
        state[key] = reading
        temp = STATE.with_suffix('.tmp')
        temp.write_text(json.dumps(state, ensure_ascii=False) + '\n')
        temp.chmod(0o600)
        temp.replace(STATE)
    return reading


def report(state, now):
    if not state:
        return '*📈 百度站長搜尋表現:* 尚無核驗讀數。'
    lines = []
    yesterday = (now.astimezone(SGT).date() - dt.timedelta(days=1)).isoformat()
    for raw in state.values():
        r = validate(raw, now)
        end = r['date_end']
        window = f"{r['date_start']}～{end}" if r['date_start'] != end else end
        status = '；最新可核窗口，昨日數據未取得' if end != yesterday else ''
        scope = '主站' if r['site'].startswith('https://www.') else '檢索站'
        lines.append(f"*📈 百度站長 {scope}／{DEVICES[r['device']]}:* "
                     f"{r['impressions']} 展現、{r['clicks']} 點擊（{window}{status}）")
    return '\n'.join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('record', 'report'))
    parser.add_argument('--input', type=Path)
    parser.add_argument('--sync-server', action='store_true')
    args = parser.parse_args()
    if args.action == 'report':
        print(report(load(), dt.datetime.now(SGT)))
        return
    text = args.input.read_text() if args.input else sys.stdin.read()
    reading = record(json.loads(text))
    if args.sync_server:
        subprocess.run(
            ['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10', 'root@114.132.74.235',
             'python3 /opt/wenshucha-seo/scripts/baidu_webmaster_report.py record'],
            input=json.dumps(reading, ensure_ascii=False), text=True, check=True, timeout=30,
        )
    else:
        print(json.dumps(reading, ensure_ascii=False))


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        print('*📈 百度站長搜尋表現:* 讀取或同步失敗，數據未知。', file=sys.stderr)
        raise SystemExit(2)
