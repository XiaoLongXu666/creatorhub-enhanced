"""Build only the PR0 evidence index; never modifies screenshot baselines."""
import hashlib
import html
import json
import re
import struct
import subprocess
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path

OUT = Path(__file__).resolve().parent
ROOT = OUT.parents[1]
def write(name, value):
    (OUT/name).write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8')
def sha(path): return hashlib.sha256(path.read_bytes()).hexdigest()
main = json.loads((OUT/'index.json').read_text())
neutral = json.loads((OUT/'neutral/index.json').read_text())
for row in neutral:
    row.update(id='neutral/'+row['id'],image='neutral/'+row['image'],styles='neutral/'+row['styles'])
rows=main+neutral
for row in rows:
    path=OUT/row['image']
    assert sha(path)==row['sha256'],row['id']
    assert (OUT/row['styles']).exists()
    row['png_dimensions']=dict(zip(['width','height'],struct.unpack('>II',path.read_bytes()[16:24])))
write('all-images.json',rows)
assert len(main)==172 and len(neutral)==36
contexts=json.loads((OUT/'contexts.json').read_text())+json.loads((OUT/'neutral/contexts.json').read_text())
for c in contexts:
    assert not c['page_errors'] and not c['blocked'],c['id']
    assert all(x['status']==404 and x['url'].endswith('/static/login-view.js') for x in c['http_errors'])
    for request in json.loads(c['mock_api_journal']):
        assert request['method']=='GET' or request['path'].endswith(('/batch-delete','/mark-read','/fetch-history')),request
write('coverage.json',{'primary_contexts':56,'primary_images':len(main),'neutral_images':len(neutral),'all_images':len(rows),
    'scenes':dict(Counter(r['scene'] for r in rows)),
    'primary_widths':dict(Counter(r['width'] for r in main)),
    'overflow_images':[r['id'] for r in rows if r['horizontal_overflow']],
    'browser_page_errors':sum(len(c['page_errors']) for c in contexts),'blocked_network_requests':sum(len(c['blocked']) for c in contexts),
    'known_login_view_404_responses':sum(len(c['http_errors']) for c in contexts)})
suites=[]
for f in sorted((OUT/'logs').glob('*.xml')):
    tree=ET.parse(f).getroot();ss=[tree] if tree.tag=='testsuite' else list(tree.iter('testsuite'))
    suites.append({'log':str(f.relative_to(OUT)),'tests':sum(int(s.get('tests',0)) for s in ss),
        'failures':sum(int(s.get('failures',0)) for s in ss),'errors':sum(int(s.get('errors',0)) for s in ss),
        'skipped':sum(int(s.get('skipped',0)) for s in ss),
        'failed_cases':[{'name':c.get('name'),'class':c.get('classname')} for s in ss for c in s.findall('testcase') if c.find('failure') is not None or c.find('error') is not None]})
write('tests-summary.json',suites)
variables={}
for file in ['app/web/index.html','app/web/appearance.css','app/web/workbench.css']:
    for n,line in enumerate((ROOT/file).read_text().splitlines(),1):
        for match in re.finditer(r'(--[a-zA-Z0-9-]+)\s*:\s*([^;}]+)',line):
            variables.setdefault(match[1],[]).append({'file':file,'line':n,'value':match[2].strip()})
write('visual-tokens.json',{'note':'Definitions include overridden values. Final values are in each screenshot styles JSON.','definitions':variables})
before=json.loads((OUT/'source-hashes-before.json').read_text())
changed=[f for f,h in before.items() if not (ROOT/f).exists() or sha(ROOT/f)!=h]
status=subprocess.check_output(['git','status','--short'],cwd=ROOT,text=True)
(OUT/'git-status-after.txt').write_text(status)
write('integrity.json',{'original_files_checked':len(before),'original_files_changed_or_missing':changed,
    'business_files_unchanged':not changed,'only_added_artifact_root':str(OUT.relative_to(ROOT)),
    'screenshot_hashes_verified':len(rows),'no_git_commit_created':True})
assert not changed,changed
parts=['<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>CreatorHub PR 0 基线证据索引</title><body>',
    '<h1>CreatorHub PR 0 基线证据索引</h1><p>只读产品基线：172 张主矩阵 + 36 张关闭提示后的补充图。208 张原始 PNG 均保留，无裁切或后期处理。不是新产品页面。</p>',
    '<p><a href="REPORT.txt">审查报告</a> · <a href="REPRODUCE.txt">复现步骤</a> · <a href="coverage.json">覆盖统计</a> · <a href="tests-summary.json">测试结果</a> · <a href="integrity.json">工作区完整性</a> · <a href="all-images.json">完整截图清单</a> · <a href="visual-tokens.json">CSS 变量来源</a> · <a href="reproducibility.json">重复采集比较</a></p>',
    '<p>固定 Chromium 149.0.7827.55，时区 Asia/Shanghai，DPR 1，高度 960。标题记录配置，链接保留完整原图；208 张图的计算样式和 SHA-256 见清单。</p>',
    '<p>已知问题：601px 日期筛选溢出；预览 login-view.js 404；1 项静态预览测试和 2 项浏览器测试失败。未修改 CSS 或断言隐藏问题。</p>']
for mode,group in [('主矩阵（保留交互后的成功/失败提示）',main),('补充桌面状态（点击原关闭提示按钮后）',neutral)]:
    parts.append('<h2>'+mode+'</h2>')
    for pf in ['douyin','xhs']:
        for theme in ['light','dark']:
            for density in ['comfortable','compact']:
                selected=[r for r in group if r['platform']==pf and r['theme']==theme and r['density']==density]
                parts.append('<details><summary>'+f'{pf} · {theme} · {density} · {len(selected)} 张'+'</summary>')
                for r in selected:
                    title=html.escape(r['id']); warning=' · 存在水平溢出' if r['horizontal_overflow'] else ''
                    parts.append(f'<figure><figcaption><a href="{r["image"]}">{title}</a>{warning} · <a href="{r["styles"]}">计算样式</a> · scroll={r["scroll"]}</figcaption><a href="{r["image"]}"><img loading="lazy" width="360" src="{r["image"]}" alt="{title}"></a></figure>')
                parts.append('</details>')
parts.append('</body></html>')
(OUT/'index.html').write_text('\n'.join(parts),encoding='utf-8')
(OUT/'checksums.sha256').write_text('\n'.join(f'{sha(p)}  {p.relative_to(OUT)}' for p in sorted(OUT.rglob('*')) if p.is_file() and p.name!='checksums.sha256' and '__pycache__' not in p.parts)+'\n')
print(json.dumps({'images':len(rows),'source_files_unchanged':len(before),'overflows':len([r for r in rows if r['horizontal_overflow']])}))
