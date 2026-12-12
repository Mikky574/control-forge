"""Learning bundle contracts use local fixtures; no browser/model execution."""
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
import unittest
from urllib.parse import parse_qsl, urlencode, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from control_forge.workspace import Workspace, WorkspaceError, page_identity, learning_task_intent, restorable_page_url


class WorkspaceLearningTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='picker-learning-bundle-')
        self.root = Path(self.temporary.name) / 'workspace'
        self.page_skill = self.root / '.capture-kit' / 'cdp-page-contract' / 'SKILL.md'
        self.learning_skill = self.page_skill.parent.parent / 'cdp-learn-and-verify' / 'SKILL.md'
        self.runtime_skill = self.page_skill.parent.parent / 'cdp-browser-runtime' / 'SKILL.md'
        self.exploration_skill = self.page_skill.parent.parent / 'cdp-light-explore' / 'SKILL.md'
        for path in (self.page_skill, self.learning_skill, self.runtime_skill, self.exploration_skill):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('# Local fixture instructions\n', encoding='utf-8')
        self.workspace = Workspace(self.root, skill_path=self.page_skill)
        self.url = 'https://example.test/orders?access_token=QUERY_SENTINEL#details'
        self.records = []
        for capture_id, label in (('cap-input', '编号输入'), ('cap-search', '查询按钮')):
            self.records.append(self.workspace.save_capture({
                'captureId': capture_id,
                'page': {'url': self.url, 'targetId': 'historical-target-before-browser-restart'},
                'control': {'tagName': 'button', 'selectors': [{'strategy': 'css', 'value': '#' + capture_id}]},
                'annotation': {'name': label, 'description': '功能：' + label, 'allowedActions': ['read']}}))
        self.connection = {'endpoint': 'http://localhost:19333/', 'targetId': 'current-selected-target'}
        self.runtime = [r'C:\Fixture Install\Picker.exe']

    def tearDown(self):
        self.temporary.cleanup()

    def export(self, **changes):
        options = {'intent': 'learn-and-verify', 'connection': self.connection,
                   'runtime_command': self.runtime}
        options.update(changes)
        return self.workspace.export_page_bundle(self.url, **options)

    def test_one_batch_exports_a_shared_scope_and_keeps_the_pagination_intent(self):
        for index, purpose in enumerate(('字段标题', '结果列表', '参数标签', '不要验证接口', '可以跳转到第二页'), 3):
            self.workspace.save_capture({'page': {'url': self.url},
                'control': {'tagName': 'a', 'selectors': [{'strategy': 'css', 'value': f'#c{index}'}]},
                'annotation': {'description': purpose}})

        def task():
            full = Path(self.export()['bundlePath'])
            return json.loads(full.with_name('learning-input.json').read_text(encoding='utf-8'))

        inferred = task()
        self.assertEqual(len(inferred['controls']), 7)
        self.assertIn('可以跳转到第二页', [control.get('intent') for control in inferred['controls']])
        self.assertEqual(inferred['taskIntent']['aspects'], ['locate', 'action'])
        self.workspace.set_page_note(self.url, '馆藏查询\n验收范围：定位、动作、接口')
        self.assertEqual(task()['taskIntent']['aspects'], ['locate', 'action', 'api'])
        self.workspace.set_page_note(self.url, '验收范围：定位')
        self.assertEqual(task()['taskIntent']['aspects'], ['locate'])
        with self.assertRaisesRegex(WorkspaceError, '验收范围'):
            self.workspace.set_page_note(self.url, '验收范围：其他')
        self.assertEqual(task()['taskIntent']['aspects'], ['locate'])

    def test_scope_inference_distinguishes_action_explicit_api_and_incidental_words(self):
        cases = {'参数标签，请求编号。不要点击。无需验证接口。': ['locate'],
                 '可以跳转到第二页': ['locate', 'action'],
                 '从接口获取论文简介': ['locate', 'action', 'api'],
                 '验证搜索请求接口并取得所需结果': ['locate', 'action', 'api']}
        for description, aspects in cases.items():
            with self.subTest(description=description):
                self.assertEqual(learning_task_intent(annotations=({'description': description},))['aspects'], aspects)

    def test_scope_inference_also_reads_page_note_for_backend_api_intent(self):
        self.assertEqual(
            learning_task_intent(
                page_note='谷歌搜索：探索后台接口，最终实现后端稳定服务',
                annotations=({'name': '搜索框', 'description': '输入关键词'},),
            )['aspects'],
            ['locate', 'action', 'api'],
        )
        self.assertEqual(
            learning_task_intent(
                page_note='只需核对元素，无需探索后台接口',
                annotations=({'name': '标题', 'description': '展示标题'},),
            )['aspects'],
            ['locate'],
        )

    def test_learning_uses_actual_endpoint_target_and_hashes_full_url_without_query_leak(self):
        bundle = self.export()
        payload = json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
        self.assertEqual(payload['taskIntent'], learning_task_intent(
            annotations=(record['annotation'] for record in self.records)))
        self.assertEqual(payload['taskIntent']['learningPlan'], 'light-explore-v2')
        self.assertEqual(payload['connection'], {
            'endpoint': 'http://localhost:19333', 'targetId': 'current-selected-target',
            'page': page_identity(self.url), 'initialUrlSha256': hashlib.sha256(self.url.encode('utf-8')).hexdigest(),
            'recovery': {'mode': 'live-tab-only'}})
        self.assertNotEqual(payload['connection']['initialUrlSha256'],
                            hashlib.sha256(page_identity(self.url)['url'].encode('utf-8')).hexdigest())
        self.assertNotIn('9222', payload['connection']['endpoint'])
        compact = json.loads(Path(bundle['bundlePath']).with_name('learning-input.json').read_text(encoding='utf-8'))
        self.assertEqual(compact['start'], {'mode': 'live-tab-only', 'origin': 'https://example.test'})
        self.assertEqual(compact['cdp'], {'endpoint': 'http://localhost:19333', 'targetId': 'current-selected-target'})
        self.assertNotIn('page', compact)
        self.assertEqual(payload['captures'][0]['capture']['page']['targetId'],
                         'historical-target-before-browser-restart')
        for path in Path(bundle['directory']).rglob('*'):
            if path.is_file():
                self.assertNotIn('QUERY_SENTINEL', path.read_text(encoding='utf-8'))
                self.assertNotIn('access_token=', path.read_text(encoding='utf-8'))
        self.assertEqual(payload['runtime'], {'command': self.runtime,
                                             'requestFlag': '--cdp-task', 'outputFlag': '--output',
                                             'pageRecovery': 'ensure-page',
                                             'workflowOperations': ['preflight', 'act-readback', 'observe-act'],
                                             'researchOperations': ['ensure-page', 'discover-controls'],
                                             'networkOperations': ['observe-network', 'query-json']})

    def test_exact_public_start_preserves_nine_parameters_order_duplicates_encoding_and_fragment(self):
        self.url = ('https://example.test/orders?q=QUESTION%20KEYWORD&view=grid&sort=date&year_from=2020&'
                    'language=zh-CN&page_size=20&tab=results&q=space+and%2Bplus&filter=%E6%A0%87%E7%AD%BE'
                    '#/list?question=a%2Bb')
        pairs = parse_qsl(urlsplit(self.url).query, keep_blank_values=True)
        self.assertEqual(len(pairs), 9)
        self.assertEqual([value for key, value in pairs if key == 'q'], ['QUESTION KEYWORD', 'space and+plus'])
        exported = self.export()
        full = Path(exported['bundlePath'])
        bundle = json.loads(full.read_text(encoding='utf-8'))
        digest = hashlib.sha256(self.url.encode('utf-8')).hexdigest()
        self.assertEqual(bundle['connection']['recovery'], {'mode': 'exact-url', 'url': self.url, 'urlSha256': digest})
        self.assertEqual(bundle['connection']['initialUrlSha256'], digest)
        self.assertEqual(bundle['page']['url'], 'https://example.test/orders')
        compact = full.with_name('learning-input.json')
        model_input = json.loads(compact.read_text(encoding='utf-8'))
        self.assertEqual(model_input['start'], {'mode': 'exact-url', 'url': self.url})
        self.assertNotIn('page', model_input)
        for path in (full.with_name('context.md'), full.with_name('task.md')):
            self.assertNotIn('QUESTION', path.read_text(encoding='utf-8'))

    def test_mixed_public_and_secret_query_is_not_partially_preserved(self):
        for extension in ('X-Amz-Credential=PRIVATE_SENTINEL',
                          'auth.session_id=PRIVATE_SENTINEL', 'client_secret=PRIVATE_SENTINEL'):
            with self.subTest(kind=extension.split('=', 1)[0]):
                self.url = 'https://example.test/orders?q=RECOVERY_QUESTION&tab=results&' + extension + '#list'
                full = Path(self.export()['bundlePath'])
                bundle = json.loads(full.read_text(encoding='utf-8'))
                self.assertEqual(bundle['connection']['recovery'], {'mode': 'live-tab-only'})
                compact = full.with_name('learning-input.json')
                self.assertEqual(json.loads(compact.read_text(encoding='utf-8'))['start'],
                                 {'mode': 'live-tab-only', 'origin': 'https://example.test'})
                for path in (full, compact, full.with_name('context.md'), full.with_name('task.md')):
                    saved = path.read_text(encoding='utf-8')
                    self.assertNotIn('PRIVATE_SENTINEL', saved)
                    self.assertNotIn('RECOVERY_QUESTION', saved)

    def test_nested_citation_popup_keeps_the_exact_live_url(self):
        citation = '/search?' + urlencode({'q': 'info:PUBLIC_DEMO_ID:catalog.example.test/',
                                             'output': 'cite', 'scirp': '0', 'hl': 'zh-CN'})
        fragment = urlencode({'d': 'gs_cit', 't': '1796208161522', 'u': citation})
        base = 'https://catalog.example.test/search?as_ylo=2026&q=demo+paper&hl=zh-CN&as_sdt=0,5'
        self.url = base + '#' + fragment
        self.workspace.save_capture({'page': {'url': self.url}, 'control': {'tagName': 'button'},
                                     'annotation': {'description': '显示公开引用'}}, capture_id='cap-cite')
        exported = self.export(capture_ids=['cap-cite'])
        self.assertEqual(exported['startMode'], 'exact-url')
        self.assertEqual(exported['startQueryCount'], 4)
        full = Path(exported['bundlePath'])
        entry = json.loads(full.with_name('learning-input.json').read_text(encoding='utf-8'))
        self.assertEqual(entry['start'], {'mode': 'exact-url', 'url': self.url})
        self.assertEqual(restorable_page_url(base + '&btnG='), base + '&btnG=')
        external = urlencode({'d': 'gs_cit', 't': '1796208161522', 'u': 'https://example.test' + citation})
        signed = urlencode({'d': 'gs_cit', 't': '1796208161522', 'u': citation + '&token=PRIVATE_SENTINEL'})
        for address in (base.replace('0,5', 'OPAQUE'), self.url.replace('catalog.example.test/search', 'example.test/search', 1),
                        base + '#' + external):
            with self.subTest(url=address):
                self.assertEqual(restorable_page_url(address), address)
        self.assertIsNone(restorable_page_url(base + '#' + signed))

    def test_wiki_search_preserves_all_nine_fields_order_and_encoding_in_handoff(self):
        wiki = 'https://wiki.example.test'
        return_address = wiki + '/#/search?value=earlier%2Bterm&searchType=all'
        pairs = [('value', '演示词 + 原样'), ('searchType', 'all'), ('currentSearchType', 'article'),
                 ('hasCategory', 'true'), ('hasSpace', 'false'), ('hasArticle', 'true'),
                 ('hasTopic', '0'), ('hasTopicArticlePermission', '1'), ('backUrl', return_address)]
        self.url = wiki + '/search?' + urlencode(pairs) + '#results'
        self.workspace.save_capture({'page': {'url': self.url}, 'control': {'tagName': 'button'},
                                     'annotation': {'description': '查询演示关键词'}}, capture_id='cap-wiki')
        exported = self.export(capture_ids=['cap-wiki'])
        self.assertEqual(exported['startMode'], 'exact-url')
        self.assertEqual(exported['startQueryCount'], 9)
        bundle = Path(exported['bundlePath'])
        full = json.loads(bundle.read_text(encoding='utf-8'))
        start = json.loads(bundle.with_name('learning-input.json').read_text(encoding='utf-8'))['start']
        self.assertEqual(start, {'mode': 'exact-url', 'url': self.url})
        self.assertEqual(parse_qsl(urlsplit(start['url']).query, keep_blank_values=True), pairs)
        self.assertEqual(full['connection']['recovery'], {
            'mode': 'exact-url', 'url': self.url,
            'urlSha256': hashlib.sha256(self.url.encode('utf-8')).hexdigest()})

    def test_return_address_preserves_public_locations_and_rejects_nested_credentials(self):
        prefix = 'https://wiki.example.test/search?value=demo&searchType=all&backUrl='
        for destination in ('', '/search?value=original&currentSearchType=all#results',
                            'https://example.test/search?q=demo', '//example.test/search?q=demo'):
            with self.subTest(destination=destination):
                url = prefix + urlencode({'return': destination}).split('=', 1)[1]
                self.assertEqual(restorable_page_url(url), url)
        for destination in ('https://user:pass@wiki.example.test/search?q=demo', '/oauth/callback?code=OPAQUE',
                            '/search?X-Goog-Signature=PRIVATE_SENTINEL',
                            '/search?q=credential%3DPRIVATE_SENTINEL'):
            with self.subTest(destination=destination):
                url = prefix + urlencode({'return': destination}).split('=', 1)[1]
                self.assertIsNone(restorable_page_url(url))
        arbitrary = ('https://example.test/orders?site_opaque=Unfamiliar%FF&article_id=abc&'
                     'code=42&state=open&flag&blank=&repeat=a&repeat=b#/ui/view:result?extra=0')
        self.assertEqual(restorable_page_url(arbitrary), arbitrary)

    def test_recovery_never_persists_nested_credentials_in_public_question_values(self):
        self.url = 'https://example.test/orders?q=token%253DPRIVATE_SENTINEL'
        full = Path(self.export()['bundlePath'])
        data = full.read_text(encoding='utf-8')
        self.assertEqual(json.loads(data)['connection']['recovery'], {'mode': 'live-tab-only'})
        self.assertNotIn('PRIVATE_SENTINEL', data)
        compact = full.with_name('learning-input.json').read_text(encoding='utf-8')
        self.assertEqual(json.loads(compact)['start'], {'mode': 'live-tab-only', 'origin': 'https://example.test'})
        self.assertNotIn('PRIVATE_SENTINEL', compact)

    def test_public_detail_url_keeps_identifier_and_search_origin(self):
        self.url='https://example.test/orders?article_id=42&source=search&q=test+paper#details'
        exported=self.export()
        entry=Path(exported['bundlePath']).with_name('learning-input.json')
        self.assertEqual(json.loads(entry.read_text(encoding='utf-8'))['start'],
                         {'mode':'exact-url','url':self.url})
        opaque = self.url.replace('article_id=42','article_id=OPAQUE')
        self.assertEqual(restorable_page_url(opaque), opaque)

    def test_file_page_live_tab_only_does_not_assign_a_web_origin(self):
        self.url = 'file:///C:/Fixture/catalog.html'
        self.workspace.save_capture({'captureId': 'cap-local', 'page': {'url': self.url},
                                     'control': {'tagName': 'button'}, 'annotation': {'description': '查看结果'}})
        bundle = self.export(capture_ids=['cap-local'])
        compact = Path(bundle['bundlePath']).with_name('learning-input.json')
        self.assertEqual(json.loads(compact.read_text(encoding='utf-8'))['start'], {'mode': 'live-tab-only'})

    def test_learning_context_and_copy_point_directly_to_the_compact_input(self):
        bundle = self.export()
        directory = Path(bundle['directory'])
        payload = json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
        context = Path(bundle['contextPath']).read_text(encoding='utf-8')
        self.assertEqual(Path(bundle['taskPath']).read_text(encoding='utf-8'), context)
        links = re.findall(r'\[[^\]]*\]\(([^)]+)\)', context)
        resolved = {(directory / link).resolve() for link in links}
        self.assertTrue(all(path.is_file() for path in resolved))
        self.assertEqual(resolved, {(directory / 'learning-input.json').resolve()})
        self.assertEqual(payload['learning']['directory'], 'learning')
        self.assertEqual((directory / payload['learning']['skillRef']).resolve(), self.learning_skill.resolve())
        self.assertEqual((directory / payload['learning']['runtimeSkillRef']).resolve(), self.runtime_skill.resolve())
        self.assertEqual(payload['learning']['phases'], ['frontend', 'backend'])
        self.assertEqual(payload['learning']['recording'], 'minimal-deltas')
        self.assertNotIn('generation', payload)
        self.assertIn((directory / payload['learning']['inputRef']).resolve(), resolved)
        self.assertTrue((directory / 'learning').is_dir())
        self.assertEqual(list((directory / 'learning').iterdir()), [])
        self.assertLess(len(context.encode('utf-8')), 2048,
                        'The context should link execution/learning instructions instead of repeating them')
        for record in self.records:
            self.assertNotIn(record['annotation']['description'], context)
        small = json.loads((directory / payload['learning']['inputRef']).read_text(encoding='utf-8'))
        self.assertEqual(small['taskIntent'], {'mode': 'learn-and-verify', 'learningPlan': 'light-explore-v2',
                                               'executionMode': 'plan-and-run', 'aspects': ['locate', 'action'],
                                               'autoLinkStages': True})
        self.assertEqual(small['schemaVersion'], 2)
        self.assertEqual(small['learning'], {'explorationSkillRef': payload['learning']['explorationSkillRef']})
        self.assertEqual((directory / small['learning']['explorationSkillRef']).resolve(), self.exploration_skill.resolve())
        self.assertNotIn('runtime', small)
        self.assertNotIn(json.dumps(self.runtime[0]), (directory / 'learning-input.json').read_text(encoding='utf-8'))
        self.assertNotIn('bundleRef', small)
        self.assertNotIn('简短确认收到后等待', context)
        self.assertNotIn('本次不连接网站', context)
        self.assertIn('原生 CDP', bundle['shortTask'])
        self.assertIn('读取 learning.explorationSkillRef 指向的 Skill', bundle['shortTask'])
        self.assertIn('先单独发一条公开的「## 执行计划」消息', bundle['shortTask'])
        self.assertIn('发出计划后直接执行', bundle['shortTask'])
        self.assertIn('旧 selector 仅供参考', bundle['shortTask'])
        self.assertNotIn('preflight', bundle['shortTask'])
        self.assertNotIn('项目运行器', bundle['shortTask'])
        self.assertIn(str(directory / 'learning-input.json'), bundle['shortTask'])
        self.assertNotIn('context.md', bundle['shortTask'])

    def test_capture_without_action_selection_keeps_selectors_in_learning_bundle(self):
        record = self.workspace.save_capture({
            'captureId': 'cap-new',
            'page': {'url': self.url},
            'control': {'tagName': 'input', 'selectors': [
                {'strategy': 'css', 'value': '#unique-order', 'matchCount': 1},
                {'strategy': 'css', 'value': 'input', 'matchCount': 2},
            ]},
            'annotation': {'name': '订单号', 'description': '填写订单号'},
        })
        bundle = self.export()
        payload = json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
        captures = {entry['captureId']: entry['capture'] for entry in payload['captures']}
        self.assertNotIn('allowedActions', self.workspace.load_capture(record['captureId'])['annotation'])
        self.assertNotIn('allowedActions', captures['cap-new']['annotation'])
        self.assertEqual(captures['cap-new']['control']['selectors'], record['control']['selectors'])
        self.assertEqual(captures['cap-input']['annotation']['allowedActions'], ['read'])

    def test_service_delivery_runtime_metadata_stays_in_full_bundle(self):
        delivery = self.page_skill.parent.parent / 'cdp-service-delivery' / 'SKILL.md'
        delivery.parent.mkdir()
        delivery.write_text('# Independent service delivery\n', encoding='utf-8')
        bundle = self.export()
        directory = Path(bundle['directory'])
        lightweight = json.loads((directory / 'learning-input.json').read_text(encoding='utf-8'))
        payload = json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
        self.assertEqual(lightweight['taskIntent'], {key: payload['taskIntent'][key]
                                                    for key in ('mode', 'learningPlan', 'executionMode', 'aspects',
                                                                'autoLinkStages')})
        self.assertNotIn('serviceDeliverySkillRef', lightweight['learning'])
        self.assertNotIn('runtime', lightweight)
        self.assertEqual((directory / payload['learning']['serviceDeliverySkillRef']).resolve(), delivery.resolve())
        self.assertEqual(payload['runtime']['command'], self.runtime)
        self.assertEqual(payload['runtime']['serviceLibraryFlag'], '--service-library')
        self.assertNotIn('serviceDeliverySkillRef', Path(bundle['contextPath']).read_text(encoding='utf-8'))

    def test_export_keeps_original_capture_evidence_and_unverified_sequence(self):
        before = {Path(record['capturePath']): Path(record['capturePath']).read_bytes()
                  for record in self.records}
        self.workspace.set_page_sequence(self.url, ['cap-search', 'cap-input'], ordered=True)
        bundle = self.export()
        payload = json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
        self.assertEqual([entry['captureId'] for entry in payload['captures']], ['cap-search', 'cap-input'])
        self.assertTrue(payload['sequence']['ordered'])
        self.assertFalse(payload['sequence']['executionValidated'])
        small = json.loads(Path(bundle['bundlePath']).with_name('learning-input.json').read_text(encoding='utf-8'))
        self.assertEqual(small['sequence'], {'ordered': True})
        self.assertEqual([entry['selector'] for entry in small['controls']], ['#cap-search', '#cap-input'])
        for path, data in before.items():
            self.assertEqual(path.read_bytes(), data)
        self.assertEqual(payload['captures'][0]['source']['sha256'],
                         hashlib.sha256(before[Path(self.records[1]['capturePath'])]).hexdigest())

    def test_planned_controls_keep_one_selector_each_without_internal_ids(self):
        self.workspace.save_capture({
            'captureId': 'cap-heavy', 'page': {'url': self.url},
            'control': {'tagName': 'button', 'text': 'BULK_TEXT ' * 100,
                        'ancestors': [{'tagName': 'div', 'text': 'BULK_ANCESTOR'}] * 10,
                        'attributes': {'class': 'BULK_CLASS ' * 80},
                        'bounds': {'x': 20, 'y': 30, 'width': 50, 'height': 60},
                        'selectors': [{'strategy': 'css', 'value': 'button', 'matchCount': 3},
                                      {'strategy': 'css', 'value': '#specific', 'matchCount': 1},
                                      {'strategy': 'css', 'value': 'body > button', 'matchCount': 3}]},
            'annotation': {'name': '测试按钮' * 30, 'description': '测试确定性定位' * 40,
                           'preconditions': '结果区已加载', 'expectedResult': '显示结果'}})
        bundle = self.export()
        directory = Path(bundle['directory'])
        payload = json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
        small_path = directory / payload['learning']['inputRef']
        small_text = small_path.read_text(encoding='utf-8')
        small = json.loads(small_text)
        control = next(item for item in small['controls'] if item['selector'] == '#specific')
        self.assertEqual(set(control), {'selector', 'intent', 'detailsRef'})
        self.assertLessEqual(len(control['intent']), 120)
        self.assertTrue(control['intent'].endswith('…'))
        self.assertNotIn('connection', small)
        for omitted in ('BULK_TEXT', 'BULK_ANCESTOR', 'BULK_CLASS', 'bounds', 'allowedActions', 'source',
                        'locationStatus', 'cap-heavy', 'captureId', '结果区已加载', '显示结果'):
            self.assertNotIn(omitted, small_text)
        self.assertLess(len(small_path.read_bytes()), len(Path(bundle['bundlePath']).read_bytes()))
        self.assertNotIn('sequence', small)
        self.assertNotIn('bundleRef', small)
        self.assertIn('BULK_ANCESTOR', Path(bundle['bundlePath']).read_text(encoding='utf-8'))
        self.assertIn('结果区已加载', Path(bundle['bundlePath']).read_text(encoding='utf-8'))
        single = self.export(capture_ids=['cap-heavy'])
        single_input = json.loads((Path(single['directory']) / 'learning-input.json').read_text(encoding='utf-8'))
        self.assertEqual(single_input['controls'], [{**control, 'detailsRef': 'annotations/control-001.json'}])

    def test_selected_control_details_preserve_conditions_and_hidden_long_intent(self):
        description = '查询当前资料。' * 25 + '请交付独立服务并启动。'
        annotation = {'name': '当前结果查询', 'description': description,
                      'preconditions': ['选中当前项目', '输入已准备的问题'],
                      'expectedResult': 'resultState=ready', 'postconditions': '保留当前问题',
                      'notes': '仅验证当前业务对象'}
        self.workspace.update_capture('cap-search', annotation)
        bundle = self.export()
        directory = Path(bundle['directory'])
        compact = json.loads((directory / 'learning-input.json').read_text(encoding='utf-8'))
        control = next(item for item in compact['controls'] if item['selector'] == '#cap-search')
        self.assertNotIn('请交付独立服务并启动。', control['intent'])
        self.assertEqual(control['detailsRef'], 'annotations/control-002.json')
        details_path = directory / control['detailsRef']
        saved_details = details_path.read_bytes()
        self.assertEqual(json.loads(saved_details), annotation)
        for forbidden in ('runtime', 'bundleRef', 'control', 'page', 'allowedActions'):
            self.assertNotIn(forbidden, json.loads(saved_details))
        self.workspace.update_capture('cap-search', {'description': '另一轮查询目标'})
        self.export()
        self.assertEqual(details_path.read_bytes(), saved_details)

    def test_short_annotations_do_not_add_detail_files_or_references(self):
        bundle = self.export()
        directory = Path(bundle['directory'])
        compact = json.loads((directory / 'learning-input.json').read_text(encoding='utf-8'))
        for control in compact['controls']:
            self.assertEqual(set(control), {'selector', 'intent'})
        self.assertNotIn('pageNoteRef', compact)
        self.assertFalse((directory / 'annotations').exists())

    def test_selector_alone_is_enough_when_intent_repeats_the_live_label(self):
        self.workspace.save_capture({'page': {'url': self.url},
            'control': {'tagName': 'button', 'domNameHint': '下载文件',
                        'selectors': [{'strategy': 'css', 'value': '#download', 'matchCount': 1}]},
            'annotation': {'name': '下载文件', 'description': '下载文件'}}, capture_id='cap-download')
        export = self.export(capture_ids=['cap-download'])
        compact = json.loads((Path(export['directory']) / 'learning-input.json').read_text(encoding='utf-8'))
        self.assertEqual(compact['controls'], [{'selector': '#download'}])

    def test_first_input_only_contains_a_preview_of_long_page_note(self):
        note = '当前目录目标。' * 40 + '本轮请把当前能力交付成独立服务并启动。'
        self.workspace.set_page_note(self.url, note)
        bundle = self.export()
        full_path = Path(bundle['bundlePath'])
        full = json.loads(full_path.read_text(encoding='utf-8'))
        compact = json.loads(full_path.with_name('learning-input.json').read_text(encoding='utf-8'))
        self.assertEqual(full['pageNote'], note)
        self.assertLessEqual(len(compact['pageNote']), 240)
        self.assertTrue(compact['pageNote'].endswith('…'))
        self.assertNotIn('本轮请把当前能力交付成独立服务并启动。', compact['pageNote'])
        self.assertEqual(compact['pageNoteRef'], 'annotations/page-note.txt')
        detail = full_path.parent / compact['pageNoteRef']
        self.assertEqual(detail.read_text(encoding='utf-8'), note + '\n')

    def test_eleven_ambiguous_captures_keep_purposes_for_the_selected_live_tab(self):
        ids = [f'cap-search-{index}' for index in range(11)]
        for index, capture_id in enumerate(ids):
            self.workspace.save_capture({
                'captureId': capture_id, 'page': {'url': self.url},
                'control': {'tagName': 'button', 'selectors': [
                    {'strategy': 'css', 'value': f'.candidate-{index}', 'matchCount': 2}]},
                'annotation': {'name': f'结果动作 {index}', 'description': f'读取第 {index} 组资料'},
            })
        exported = self.export(capture_ids=ids)
        raw = Path(exported['bundlePath'])
        model_text = raw.with_name('learning-input.json').read_text(encoding='utf-8')
        compact = json.loads(model_text)
        self.assertEqual(compact['cdp']['targetId'], 'current-selected-target')
        self.assertEqual(compact['controls'], [
            {'name': f'结果动作 {index}', 'intent': f'读取第 {index} 组资料'}
            for index in range(len(ids))])
        self.assertEqual(set(compact['learning']), {'explorationSkillRef'})
        for omitted in ('candidate-', 'captureId', 'locator', 'runtime', 'preflight', 'bundleRef'):
            self.assertNotIn(omitted, model_text)
        self.assertIn('.candidate-10', raw.read_text(encoding='utf-8'))

    def test_role_scope_survives_storage_full_snapshot_and_lightweight_runtime_preference(self):
        scoped = {'strategy': 'role', 'role': 'link', 'name': '2',
                  'scope': '#pagination a', 'matchCount': 1}
        record = self.workspace.save_capture({
            'captureId': 'cap-page-two', 'page': {'url': self.url},
            'control': {'tagName': 'a',
                        'selectors': [{'strategy': 'css', 'value': '#pagination a[aria-label="第2页"]'}],
                        'locatorCandidates': [scoped]},
            'annotation': {'name': '第二页', 'description': '读取当前筛选条件的第二页'}})
        stored = self.workspace.load_capture(record['captureId'])
        self.assertEqual(stored['control']['locatorCandidates'], [scoped])
        raw_path = Path(record['capturePath'])
        before = raw_path.read_bytes()
        bundle = self.export(capture_ids=[record['captureId']])
        payload = json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
        snapshot = next(item['capture'] for item in payload['captures'] if item['captureId'] == record['captureId'])
        self.assertEqual(snapshot['control']['locatorCandidates'], [scoped])
        small = json.loads((Path(bundle['directory']) / payload['learning']['inputRef']).read_text(encoding='utf-8'))
        self.assertEqual(small['controls'], [{'selector': '#pagination a[aria-label="第2页"]',
                                              'intent': '读取当前筛选条件的第二页'}])
        self.assertEqual(raw_path.read_bytes(), before)

    def test_known_nonunique_locators_are_not_suggested_to_the_model(self):
        self.workspace.save_capture({
            'captureId': 'cap-ambiguous', 'page': {'url': self.url},
            'control': {'tagName': 'button', 'selectors': [
                {'strategy': 'css', 'value': 'button.search', 'matchCount': 3},
                {'strategy': 'css', 'value': '#expired', 'matchCount': 0},
                {'strategy': 'css', 'value': '.repeated', 'unique': False},
                {'strategy': 'css', 'value': '.contradictory', 'unique': False, 'matchCount': 1},
                {'strategy': 'css', 'value': '#mistyped-count', 'matchCount': True},
            ]}, 'annotation': {'description': '按用途在当前页面核对结果按钮'},
        })
        bundle = self.export(capture_ids=['cap-ambiguous'])
        root = Path(bundle['directory'])
        small = json.loads((root / 'learning-input.json').read_text(encoding='utf-8'))
        full = json.loads((root / 'page-bundle.json').read_text(encoding='utf-8'))
        self.assertNotIn('selector', small['controls'][0])
        self.assertEqual(small['controls'][0]['intent'], '按用途在当前页面核对结果按钮')
        self.assertEqual(len(next(item['capture']['control']['selectors'] for item in full['captures']
                                  if item['captureId'] == 'cap-ambiguous')), 5)

    def test_invalid_role_scope_drops_whole_candidate_instead_of_broadening_to_page(self):
        safe = {'strategy': 'role', 'role': 'link', 'name': '下一页', 'scope': '#pagination a'}
        for index, scope in enumerate((None, 42, True, '', '[value="PRIVATE_SCOPE_SENTINEL"]',
                                       'Bearer PRIVATE_SCOPE_SENTINEL')):
            with self.subTest(scope=scope):
                capture_id = f'cap-invalid-scope-{index}'
                self.workspace.save_capture({
                    'captureId': capture_id, 'page': {'url': self.url},
                    'control': {'tagName': 'a', 'locatorCandidates': [
                        {'strategy': 'role', 'role': 'link', 'name': '2', 'scope': scope}, safe]},
                    'annotation': {'name': '分页', 'description': '限定分页区域中的链接'}})
                self.assertEqual(self.workspace.load_capture(capture_id)['control']['locatorCandidates'], [safe])
                bundle = self.export(capture_ids=[capture_id])
                payload = json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
                snapshot = next(item['capture'] for item in payload['captures'] if item['captureId'] == capture_id)
                self.assertEqual(snapshot['control']['locatorCandidates'], [safe])
                small = json.loads((Path(bundle['directory']) / payload['learning']['inputRef']).read_text(encoding='utf-8'))
                self.assertEqual(small['controls'], [{'name': '分页', 'intent': '限定分页区域中的链接'}])

    def test_private_scope_drops_entire_exported_locator_instead_of_only_its_constraint(self):
        for index, scope in enumerate(('[data-token="PRIVATE_SCOPE_SENTINEL"]',
                                       'a[href="file:///C:/Private/PRIVATE_SCOPE_SENTINEL.html"]')):
            with self.subTest(scope=scope):
                capture_id = f'cap-private-scope-{index}'
                self.workspace.save_capture({
                    'captureId': capture_id, 'page': {'url': self.url},
                    'control': {'tagName': 'a', 'selectors': [
                        {'strategy': 'role', 'role': 'link', 'name': '2', 'scope': scope}]},
                    'annotation': {'name': '分页', 'description': '读取已限定区域'}})
                bundle = self.export(capture_ids=[capture_id])
                full_path = Path(bundle['bundlePath'])
                payload = json.loads(full_path.read_text(encoding='utf-8'))
                snapshot = next(item['capture'] for item in payload['captures'] if item['captureId'] == capture_id)
                self.assertEqual(snapshot['control']['selectors'], [])
                small_path = Path(bundle['directory']) / payload['learning']['inputRef']
                small = json.loads(small_path.read_text(encoding='utf-8'))
                self.assertNotIn('selector', small['controls'][0])
                for path in (full_path, small_path):
                    self.assertNotIn('PRIVATE_SCOPE_SENTINEL', path.read_text(encoding='utf-8'))

    def test_missing_or_invalid_connection_runtime_or_intent_creates_no_bundle(self):
        invalid = [
            {'connection': None}, {'connection': {}},
            {'connection': {'endpoint': self.connection['endpoint'], 'targetId': ''}},
            {'connection': {'endpoint': 'https://remote.example.test:9222', 'targetId': 'selected'}},
            {'runtime_command': None}, {'runtime_command': []},
            {'runtime_command': ['']}, {'runtime_command': 'Picker.exe --shell'},
            {'intent': 'make-up-a-mode'},
        ]
        for case, changes in enumerate(invalid):
            with self.subTest(case=case):
                with self.assertRaises(WorkspaceError):
                    self.export(**changes)
                self.assertFalse((self.root / 'page-bundles').exists())

    def test_missing_learning_skill_or_page_skill_creates_no_bundle(self):
        self.learning_skill.unlink()
        with self.assertRaisesRegex(WorkspaceError, '学习验证技能'):
            self.export()
        self.assertFalse((self.root / 'page-bundles').exists())
        self.learning_skill.write_text('# Restored fixture\n', encoding='utf-8')
        self.page_skill.unlink()
        with self.assertRaises(WorkspaceError):
            self.export()
        self.assertFalse((self.root / 'page-bundles').exists())

    def test_missing_independent_runtime_skill_creates_no_bundle(self):
        self.runtime_skill.unlink()
        with self.assertRaisesRegex(WorkspaceError, '独立 CDP 操作技能'):
            self.export()
        self.assertFalse((self.root / 'page-bundles').exists())

    def test_missing_exploration_skill_creates_no_bundle(self):
        self.exploration_skill.unlink()
        with self.assertRaisesRegex(WorkspaceError, '轻量探索技能'):
            self.export()
        self.assertFalse((self.root / 'page-bundles').exists())

    def test_legacy_default_and_explicit_receipt_keep_old_format(self):
        for intent in (None, 'context-only'):
            with self.subTest(intent=intent):
                bundle = self.workspace.export_page_bundle(self.url, intent=intent)
                payload = json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
                for key in ('taskIntent', 'connection', 'runtime', 'learning'):
                    self.assertNotIn(key, payload)
                self.assertFalse(payload['generation']['networkOrBrowserActionsAllowed'])
                self.assertFalse(payload['generation']['businessActionsAllowed'])
                context = Path(bundle['contextPath']).read_text(encoding='utf-8')
                self.assertIn('只接收和理解控件上下文', context)
                self.assertIn('等待用户下一条要求', context)
                self.assertFalse((Path(bundle['directory']) / 'learning').exists())
                self.assertFalse((Path(bundle['directory']) / 'learning-input.json').exists())


if __name__ == '__main__':
    unittest.main()
