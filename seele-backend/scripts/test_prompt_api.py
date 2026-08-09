"""临时验证提示词分段 API"""

import json
import sys
import urllib.request

sys.path.insert(0, '.')

from app.config import APP_VERSION, get_settings
from app.services import backtest_engine

BASE = 'http://127.0.0.1:9000/api'


def req(method, path, data=None, token=None):
    body = json.dumps(data).encode('utf-8') if data is not None else None
    r = urllib.request.Request(BASE + path, data=body, method=method)
    r.add_header('Content-Type', 'application/json')
    r.add_header('X-Client-Version', APP_VERSION)
    if token:
        r.add_header('Authorization', f'Bearer {token}')
    with urllib.request.urlopen(r, timeout=200) as resp:
        return json.loads(resp.read().decode('utf-8'))


def main():
    settings = get_settings()
    tok = req('POST', '/auth/login', {'password': settings.admin_password})['data']['token']
    print('login OK')

    data = req('GET', '/backtest/prompt', token=tok)['data']
    segs = data['segments']
    current_version = data['version']
    print(f'GET version={current_version} segments:', len(segs), [s['segment_key'] for s in segs])

    by_key = {s['segment_key']: s for s in segs}
    discipline_default = next(
        s['content'] for s in backtest_engine.DEFAULT_PROMPT_SEGMENTS
        if s['segment_key'] == 'discipline'
    )

    # 1) 更新受保护段 + 可编辑段
    upd = req('PUT', '/backtest/prompt', {'segments': [
        {'segment_key': 'output', 'content': 'HACK_SHOULD_BE_IGNORED'},
        {'segment_key': 'discipline', 'content': '【决策纪律】测试修改后的内容。'},
    ], 'note': '测试保存 v2'}, token=tok)['data']
    print('PUT updated keys:', upd)

    segs2 = req('GET', '/backtest/prompt', token=tok)['data']['segments']
    by2 = {s['segment_key']: s['content'] for s in segs2}
    print('protected output unchanged:', by2['output'].startswith('【输出格式】'))
    print('editable discipline changed:', by2['discipline'])

    # 2) 恢复默认
    req('PUT', '/backtest/prompt', {'segments': [
        {'segment_key': 'discipline', 'content': discipline_default},
    ], 'note': '恢复默认'}, token=tok)
    segs3 = req('GET', '/backtest/prompt', token=tok)['data']['segments']
    by3 = {s['segment_key']: s['content'] for s in segs3}
    print('discipline restored:', by3['discipline'] == discipline_default)

    # 3) AI 润色（真实调用，仅一个分段）
    polished = req('POST', '/backtest/prompt/polish', {'segments': [
        {'segment_key': 'buy', 'content': by_key['buy']['content']},
    ], 'focus': '更强调板块龙头与量价配合'}, token=tok)['data']
    print('polish keys:', list(polished['polished'].keys()))
    print('polished buy preview:', polished['polished'].get('buy', '')[:120])

    # 4) 版本功能
    versions = req('GET', '/backtest/prompt/versions', token=tok)['data']
    print('versions:', [(v['version'], v['note']) for v in versions])
    detail = req('GET', f"/backtest/prompt/versions/{versions[0]['version']}", token=tok)['data']
    print('version detail:', detail['version'], 'segments:', len(detail['segments']))
    restored = req('POST', '/backtest/prompt/restore', {
        'version': versions[0]['version'],
        'note': f"测试回滚至 v{versions[0]['version']}",
    }, token=tok)['data']
    print('restore result:', restored)
    cur = req('GET', '/backtest/prompt', token=tok)['data']
    print('after restore current version:', cur['version'])


if __name__ == '__main__':
    main()
