"""Record-management tests with fakes/withdrawn native widgets; no external apps."""
import copy
import json
from pathlib import Path
import queue
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from control_forge import app
from control_forge.workspace import Workspace, WorkspaceError


class Value:
    def __init__(self, value=None):
        self.value = value

    def get(self):
        return self.value

    def set(self, value):
        self.value = value


class Widget:
    def __init__(self):
        self.options = {}

    def configure(self, **options):
        self.options.update(options)

    def winfo_exists(self):
        return True


class Combo(Widget):
    def __init__(self):
        super().__init__()
        self.index = 0

    def current(self):
        return self.index


class RecordList(Widget):
    def __init__(self):
        super().__init__()
        self.records = {}
        self.selected = ()
        self.busy = self.ordered = False

    def set_records(self, records, selected_id=None):
        self.records = {record['captureId']: record for record in records}
        previous = (self.selected or (None,))[0]
        selected = (selected_id if selected_id in self.records else previous
                    if previous in self.records else next(iter(self.records), None))
        self.selected = (selected,) if selected is not None else ()

    def set_empty_text(self, text):
        self.empty_text = text

    def selection(self):
        return self.selected

    def select(self, selected):
        self.selected = (selected,) if selected in self.records else ()

    def set_busy(self, value):
        self.busy = value

    def set_ordered(self, value):
        self.ordered = value


class AppRecordTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='picker-app-records-')
        self.workspace = Workspace(Path(self.temporary.name))
        self.page = 'https://example.test/orders'
        self.other = 'https://example.test/customers'
        self.first = self.workspace.save_capture(self.card('cap-first', self.page, '编号'))
        self.second = self.workspace.save_capture(self.card('cap-second', self.page, '查询'))
        self.foreign = self.workspace.save_capture(self.card('cap-other', self.other, '客户'))
        self.picker = self.controller()

    def tearDown(self):
        self.temporary.cleanup()

    @staticmethod
    def card(capture_id, page, name):
        return {'captureId': capture_id, 'page': {'url': page},
                'control': {'tagName': 'button', 'text': name,
                            'selectors': [{'strategy': 'css', 'value': '#' + capture_id, 'matchCount': 1}],
                            'bounds': {'x': 10, 'y': 20, 'width': 100, 'height': 30}},
                'annotation': {'name': name, 'description': '功能：' + name,
                               'allowedActions': ['read'], 'preconditions': '原前置条件',
                               'expectedResult': '原预期结果'}}

    def controller(self):
        picker = app.PickerApp.__new__(app.PickerApp)
        picker.root = SimpleNamespace()
        picker.client = None
        picker.current_target = None
        picker.pages = [{'id': 'orders', 'url': self.page}, {'id': 'customers', 'url': self.other}]
        picker.page_combo = Combo()
        picker.record_list = RecordList()
        picker.records = {record['captureId']: record for record in self.workspace.list_captures()}
        picker._page_records = []
        picker.sequence_ordered = Value(False)
        picker.status = Value('')
        picker.saved_status = Value('')
        picker.records_heading = Value('')
        picker.editor_window = None
        picker.exporting = picker.sending = picker.closing = picker.connecting = False
        picker.capture_enabled = False
        picker.pending_count = 0
        picker._pending_save_count = lambda: picker.pending_count
        picker._workspace = lambda: self.workspace
        picker._queue_fit = lambda *args: None
        picker.logs = []
        picker._log = picker.logs.append
        for name in ('sequence_check', 'connect_button',
                     'disconnect_button', 'send_button', 'export_button'):
            setattr(picker, name, Widget())
        picker._update_saved_status()
        return picker

    def test_selected_page_lists_only_its_controls_and_resets_foreign_selection(self):
        picker = self.picker
        self.assertEqual(set(picker.record_list.records), {'cap-first', 'cap-second'})
        picker.record_list.select('cap-second')
        picker.page_combo.index = 1
        picker._update_saved_status()
        self.assertEqual(list(picker.record_list.records), ['cap-other'])
        self.assertEqual(picker._selected_record()['captureId'], 'cap-other')
        self.assertIn('1 项', picker.saved_status.get())
        picker.page_combo.index = -1
        picker._update_saved_status()
        self.assertEqual(picker.record_list.records, {})
        self.assertIsNone(picker._selected_record())

    def test_annotation_edit_preserves_page_and_all_locator_evidence(self):
        before = self.workspace.load_capture('cap-first')
        updated = self.picker._store_record_annotation('cap-first', {
            'name': '订单编号', 'description': '先填写订单编号',
            'preconditions': '必须已登录且知道编号', 'expectedResult': '编号出现在筛选条件',
            'allowedActions': ['read', 'fill']})
        for field in ('name', 'description', 'preconditions', 'expectedResult', 'allowedActions'):
            self.assertEqual(self.workspace.load_capture('cap-first')['annotation'][field], updated['annotation'][field])
        self.assertEqual(updated['control'], before['control'])
        self.assertEqual(updated['page'], before['page'])
        self.assertEqual(self.picker.record_list.records['cap-first']['annotation']['name'], '订单编号')
        self.assertEqual(self.picker._selected_record()['captureId'], 'cap-first')
        self.assertEqual(self.workspace.load_capture('cap-other')['annotation']['name'], '客户')

    def test_saved_capture_is_selected_only_when_it_belongs_to_the_current_page(self):
        picker = self.picker
        added = self.workspace.save_capture(self.card('cap-new', self.page, '新控件'))
        picker.records[added['captureId']] = added
        picker._update_saved_status(added['captureId'])
        self.assertEqual(picker.record_list.selection(), ('cap-new',))
        foreign = self.workspace.save_capture(self.card('cap-new-other', self.other, '另页控件'))
        picker.records[foreign['captureId']] = foreign
        picker._update_saved_status(foreign['captureId'])
        self.assertEqual(picker.record_list.selection(), ('cap-new',))
        self.assertNotIn('cap-new-other', picker.record_list.records)

    def test_capture_ack_uses_live_url_and_keeps_it_when_disconnected(self):
        picker=self.picker
        picker.closed=False;picker.root.after=lambda *_:None
        picker.events=queue.Queue();picker.connection_generation=7
        picker.capture_status=Value();picker.endpoint_entry=Widget()
        picker.client=SimpleNamespace(connected=True)
        picker.current_target=dict(picker.pages[0])
        live_url=self.other+'?from=redirect'
        picker.events.put(('capture-mode',(7,True,live_url)))
        picker._drain()
        self.assertEqual(list(picker.record_list.records),['cap-other'])
        self.assertEqual(picker.current_identity,app.identity(live_url))
        picker.client=None
        picker._reset_connection()
        self.assertEqual(picker.pages[0]['url'],live_url)
        self.assertEqual(list(picker.record_list.records),['cap-other'])

    def test_main_spa_route_updates_record_filter_but_child_route_does_not(self):
        picker=self.picker
        picker.connection_generation=7;picker._main_frame_id='root'
        picker.client=SimpleNamespace(connected=True)
        picker.current_target=dict(picker.pages[0]);picker.current_identity=app.identity(self.page)
        picker.capture_enabled=True;workers=[];picker._background=workers.append
        event=lambda frame,url:{'method':'Page.navigatedWithinDocument','params':{'frameId':frame,'url':url}}
        picker._handle_cdp(event('child',self.other))
        self.assertEqual(set(picker.record_list.records),{'cap-first','cap-second'})
        picker._handle_cdp(event('root',self.page+'?q=changed'))
        self.assertEqual(workers,[],'Query-only change keeps the same capture route')
        picker._handle_cdp(event('root',self.other))
        self.assertEqual(list(picker.record_list.records),['cap-other'])
        self.assertEqual(workers,[],'Moving to a same-origin route keeps the recording active')
        self.assertTrue(picker.capture_enabled)
        self.assertEqual(picker.current_identity,app.identity(self.other))

    def test_changed_endpoint_requires_new_page_discovery(self):
        picker=self.picker
        picker._pages_endpoint='http://127.0.0.1:9224'
        picker.endpoint=Value('http://127.0.0.1:9223')
        picker.connect_page()
        self.assertFalse(picker.connecting)
        self.assertIn('刷新后重新选择',picker.status.get())

    def test_page_note_alone_has_no_control_and_reports_workspace_total(self):
        picker=self.picker
        page='https://example.test/note-only'
        picker.pages.append({'id':'note-only','url':page})
        picker.page_combo.index=2
        picker._store_page_note(picker._selected_page(),'供后续核对范围。')
        self.assertEqual(picker.record_list.records,{})
        self.assertIn('本页 0 个控件',picker.saved_status.get())
        self.assertIn('当前目录共 3 项',picker.saved_status.get())
        self.assertIn('页面说明已保存',picker.saved_status.get())
        self.assertEqual(picker.record_list.empty_text,'说明已保存 · 右键标注控件')

    def test_delete_requires_confirmation_refreshes_list_and_preserves_exported_snapshot(self):
        picker = self.picker
        bundle = self.workspace.export_page_bundle(self.page)
        path = Path(bundle['bundlePath'])
        before = path.read_bytes()
        picker.record_list.select('cap-first')
        with patch.object(app.messagebox, 'askyesno', return_value=False) as confirm:
            picker.delete_selected_record()
        confirm.assert_called_once()
        self.assertIn('cap-first', picker.record_list.records)
        with patch.object(app.messagebox, 'askyesno', return_value=True):
            picker.delete_selected_record()
        self.assertNotIn('cap-first', picker.record_list.records)
        self.assertNotIn('cap-first', picker.records)
        self.assertEqual([record['captureId'] for record in self.workspace.list_page_captures(self.page)], ['cap-second'])
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(json.loads(before)['captureCount'], 2)
        self.assertEqual(self.workspace.load_capture('cap-other')['captureId'], 'cap-other')

    def test_move_and_order_declaration_survive_controller_reload_and_export(self):
        picker = self.picker
        picker.record_list.select('cap-second')
        picker.move_selected_record(-1)
        self.assertEqual(list(picker.record_list.records), ['cap-second', 'cap-first'])
        self.assertTrue(picker.sequence_ordered.get())
        reopened = Workspace(self.workspace.root)
        self.assertEqual([record['captureId'] for record in reopened.list_page_captures(self.page)], ['cap-second', 'cap-first'])
        self.assertTrue(reopened.page_sequence(self.page)['ordered'])
        picker.sequence_ordered.set(False)
        picker.save_sequence_declaration()
        self.assertFalse(reopened.page_sequence(self.page)['ordered'])
        picker._refresh_record_list(picker._selected_page())
        self.assertFalse(picker.sequence_ordered.get())
        bundle = reopened.export_page_bundle(self.page)
        payload = json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
        self.assertEqual([record['captureId'] for record in payload['captures']], ['cap-second', 'cap-first'])
        self.assertEqual([record['captureId'] for record in reopened.list_page_captures(self.other)], ['cap-other'])

    def test_open_editor_blocks_both_copy_and_send_without_starting_background_work(self):
        picker = self.picker
        editor = SimpleNamespace(lift=lambda: None)
        picker.editor_window = editor
        picker._background = lambda action: self.fail('An open editor must not start background work')
        for send in (False, True):
            with self.subTest(send=send):
                picker._begin_page_task(send=send)
                self.assertIn('保存或取消', picker.status.get())
                self.assertFalse(picker.exporting)
                self.assertFalse(picker.sending)

    def test_busy_state_disables_record_buttons_and_blocks_mutation_entry_points(self):
        picker = self.picker
        for state in ('exporting', 'sending', 'closing', 'pending_count'):
            with self.subTest(state=state):
                setattr(picker, state, True)
                before = copy.deepcopy(self.workspace.load_capture('cap-first'))
                order = [record['captureId'] for record in self.workspace.list_page_captures(self.page)]
                picker._record_selection_changed()
                self.assertTrue(picker.record_list.busy)
                self.assertEqual(picker.sequence_check.options['state'], 'disabled')
                with patch.object(app.tk, 'Toplevel', side_effect=AssertionError('No editor while busy')), \
                     patch.object(app.messagebox, 'askyesno', side_effect=AssertionError('No deletion while busy')):
                    picker.edit_selected_record()
                    picker.delete_selected_record()
                    picker.move_selected_record(1)
                    picker.save_sequence_declaration()
                self.assertEqual(self.workspace.load_capture('cap-first'), before)
                self.assertEqual([record['captureId'] for record in self.workspace.list_page_captures(self.page)], order)
                setattr(picker, state, False)

    def test_editor_commit_rechecks_busy_state_when_save_started_after_editor_opened(self):
        picker = self.picker
        picker.editor_window = SimpleNamespace(lift=lambda: None)
        for state in ('exporting', 'sending', 'closing', 'pending_count'):
            with self.subTest(state=state):
                before = self.workspace.load_capture('cap-first')
                setattr(picker, state, True)
                try:
                    picker._store_record_annotation('cap-first', {'name': '必须被拦住', 'description': '不应写入'})
                except (ValueError, RuntimeError):
                    pass
                finally:
                    setattr(picker, state, False)
                self.assertEqual(self.workspace.load_capture('cap-first'), before)

    def test_rejected_sequence_toggle_restores_persisted_checkbox_value(self):
        picker = self.picker
        self.assertFalse(self.workspace.page_sequence(self.page)['ordered'])
        picker.pending_count = 1
        picker.sequence_ordered.set(True)  # A Tk checkbutton changes its variable before command.
        picker.save_sequence_declaration()
        self.assertFalse(self.workspace.page_sequence(self.page)['ordered'])
        self.assertFalse(picker.sequence_ordered.get())

    def test_page_note_is_separate_from_controls_and_follows_only_selected_page(self):
        picker=self.picker
        self.workspace.set_page_note(self.page,'查询前核对当前项目。\n结果按订单编号回读。')
        self.workspace.set_page_note(self.other,'客户页面说明')
        before=self.workspace.page_sequence(self.page)
        picker._update_saved_status()
        self.assertEqual(picker._page_note,'查询前核对当前项目。\n结果按订单编号回读。')
        self.assertIn('有说明',picker.records_heading.get())
        self.assertEqual(list(picker.record_list.records),['cap-first','cap-second'])
        self.assertEqual(self.workspace.page_sequence(self.page),before)
        picker.page_combo.index=1;picker._update_saved_status()
        self.assertEqual(picker._page_note,'客户页面说明')
        self.assertEqual(list(picker.record_list.records),['cap-other'])
        picker.page_combo.index=-1;picker._update_saved_status()
        self.assertEqual(picker._page_note,'')
        self.assertNotIn('有说明',picker.records_heading.get())

    def test_note_save_rechecks_page_workspace_pending_and_external_note_changes(self):
        picker=self.picker
        picker._store_page_note(picker._selected_page(),'先核对当前项目。',workspace=self.workspace,expected_note='')
        self.assertEqual(self.workspace.page_note(self.page),'先核对当前项目。')
        for state in ('exporting','sending','closing','connecting','pending_count'):
            with self.subTest(state=state):
                setattr(picker,state,True)
                with self.assertRaises(RuntimeError):picker._store_page_note(picker._selected_page(),'不能写入')
                setattr(picker,state,False)
        page=picker._selected_page()
        picker.page_combo.index=1
        with self.assertRaisesRegex(RuntimeError,'网页或资料目录'):
            picker._store_page_note(page,'不应写到另一页',workspace=self.workspace)
        picker.page_combo.index=0
        other_workspace=Workspace(self.workspace.root/'another-workspace')
        with self.assertRaisesRegex(RuntimeError,'网页或资料目录'):
            picker._store_page_note(page,'不应换目录',workspace=other_workspace)
        with self.assertRaisesRegex(WorkspaceError,'刚有变化'):
            picker._store_page_note(page,'不能覆盖外部新说明',expected_note='旧说明')
        self.assertEqual(self.workspace.page_note(self.page),'先核对当前项目。')
        self.assertEqual(self.workspace.page_note(self.other),'')

    def test_clear_controls_confirms_and_preserves_note_other_page_and_old_bundle(self):
        picker=self.picker
        self.workspace.set_page_note(self.page,'本页先核对当前项目。')
        picker._update_saved_status()
        exported=self.workspace.export_page_bundle(self.page)
        snapshot=Path(exported['bundlePath']).read_bytes()
        with patch.object(app.messagebox,'askyesno',return_value=False) as confirm:
            picker.clear_page_controls()
        confirm.assert_called_once()
        self.assertEqual(len(self.workspace.list_page_captures(self.page)),2)
        with patch.object(app.messagebox,'askyesno',return_value=True):picker.clear_page_controls()
        self.assertEqual(self.workspace.list_page_captures(self.page),[])
        self.assertEqual(picker.record_list.records,{})
        self.assertEqual(self.workspace.page_note(self.page),'本页先核对当前项目。')
        self.assertEqual(picker._page_note,'本页先核对当前项目。')
        self.assertIn('有说明',picker.records_heading.get())
        self.assertEqual([item['captureId'] for item in self.workspace.list_page_captures(self.other)],['cap-other'])
        self.assertEqual(set(picker.records),{'cap-other'})
        self.assertEqual(Path(exported['bundlePath']).read_bytes(),snapshot)

    def test_clear_does_not_delete_when_controls_or_page_change_during_confirmation(self):
        picker=self.picker
        def add_capture(*args,**kwargs):
            self.workspace.save_capture(self.card('cap-new',self.page,'确认期间新标注'))
            return True
        with patch.object(app.messagebox,'askyesno',side_effect=add_capture):picker.clear_page_controls()
        self.assertEqual(len(self.workspace.list_page_captures(self.page)),3)
        self.assertIn('变化',picker.status.get())
        def change_page(*args,**kwargs):
            picker.page_combo.index=1
            return True
        with patch.object(app.messagebox,'askyesno',side_effect=change_page):picker.clear_page_controls()
        self.assertEqual(len(self.workspace.list_page_captures(self.page)),3)
        self.assertEqual(len(self.workspace.list_page_captures(self.other)),1)
        self.assertIn('网页或资料目录',picker.status.get())

    def test_remove_note_requires_confirmation_and_keeps_controls(self):
        picker=self.picker
        self.workspace.set_page_note(self.page,'保留控件，仅移除说明。');picker._update_saved_status()
        with patch.object(app.messagebox,'askyesno',return_value=False):picker.remove_page_note()
        self.assertTrue(self.workspace.page_note(self.page))
        with patch.object(app.messagebox,'askyesno',return_value=True):picker.remove_page_note()
        self.assertEqual(self.workspace.page_note(self.page),'')
        self.assertNotIn('有说明',picker.records_heading.get())
        self.assertEqual(len(self.workspace.list_page_captures(self.page)),2)

    def test_collect_menu_uses_existing_connection_entry_and_blocks_busy_changes(self):
        picker=self.picker
        with patch.object(picker,'connect_and_capture') as connect:
            picker.collect_page_controls()
            connect.assert_called_once()
            picker.capture_enabled=True;picker.collect_page_controls()
            connect.assert_called_once()
        picker.capture_enabled=False
        for state in ('exporting','sending','closing','connecting','pending_count'):
            with self.subTest(state=state),patch.object(picker,'connect_and_capture') as connect, \
                    patch.object(app.messagebox,'askyesno') as confirm,patch.object(app.tk,'Toplevel') as editor:
                setattr(picker,state,True)
                picker.collect_page_controls();picker.clear_page_controls();picker.remove_page_note();picker.edit_page_note()
                connect.assert_not_called();confirm.assert_not_called();editor.assert_not_called()
                setattr(picker,state,False)


class HiddenTkRecordTests(unittest.TestCase):
    """Native widgets stay withdrawn; no desktop application is driven."""

    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='picker-hidden-records-')
        self.root = app.tk.Tk()
        self.root.withdraw()
        self.picker = app.PickerApp(self.root, workspace_path=Path(self.temporary.name),settings_path=Path(self.temporary.name)/'local-settings.json')
        # Allocate real child widths without mapping the withdrawn host.
        body = self.picker._layout_specs[str(self.root)][1]
        body.pack_forget()
        body.place(x=0, y=0, width=self.picker.palette_width,
                   height=self.root.winfo_screenheight())
        self.workspace = self.picker._workspace()
        self.page = 'https://example.test/orders'
        for capture_id, name in (('cap-first', '编号'), ('cap-second', '查询')):
            self.workspace.save_capture(AppRecordTests.card(capture_id, self.page, name))
        self.picker.pages = [{'id': 'fixture-orders', 'url': self.page}]
        self.picker.page_combo.configure(values=('虚构订单页',))
        self.picker.page_combo.current(0)
        self.picker.reload_records()
        self.root.update_idletasks()

    def tearDown(self):
        self.picker.closed = True
        for specification in list(self.picker._layout_specs.values()):
            self.picker._forget_window_layout(specification[0])
        for callback in self.root.tk.splitlist(self.root.tk.call('after', 'info')):
            try:
                # Keep callback command ownership with its actual root or
                # Toplevel; root.after_cancel would delete a child's Tcl
                # command without removing it from that child's registry.
                self.root.tk.call('after', 'cancel', callback)
            except app.tk.TclError:
                pass
        self.root.destroy()
        self.temporary.cleanup()

    @staticmethod
    def descendants(widget):
        result = []
        for child in widget.winfo_children():
            result.append(child)
            result.extend(HiddenTkRecordTests.descendants(child))
        return result

    def open_hidden_editor(self):
        original = app.tk.Toplevel

        def hidden(*args, **kwargs):
            window = original(*args, **kwargs)
            window.withdraw()
            # A withdrawn fixture cannot acquire a visible-window grab. The
            # record editor and its native entry/text/button widgets are real.
            window.grab_set = lambda: None
            return window

        with patch.object(app.tk, 'Toplevel', side_effect=hidden):
            capture_id = self.picker._selected_record()['captureId']
            self.picker.record_list.cards[capture_id]['buttons']['edit'].invoke()
        self.root.update_idletasks()
        return self.picker.editor_window

    def open_hidden_note_editor(self):
        original=app.tk.Toplevel
        def hidden(*args,**kwargs):
            window=original(*args,**kwargs);window.withdraw();window.grab_set=lambda:None;return window
        with patch.object(app.tk,'Toplevel',side_effect=hidden):self.picker.records_add_menu.invoke(0)
        self.root.update_idletasks()
        return self.picker.editor_window

    def test_project_cdp_launcher_binding_tracks_the_actual_picker_installation(self):
        launcher_dir=Path(self.temporary.name)/'.capture-kit/cdp-browser-runtime/scripts'
        binding=launcher_dir/'runtime.local.json'
        self.assertTrue((launcher_dir/'run-job.ps1').is_file())
        self.assertEqual(json.loads(binding.read_text(encoding='utf-8')),
                         {'schemaVersion':1,'command':app.cdp_runtime_command()})
        moved=[str(Path(self.temporary.name)/'portable'/'CDP-Control-Picker.exe')]
        with patch.object(app,'cdp_runtime_command',return_value=moved):
            self.picker._workspace()
        self.assertEqual(json.loads(binding.read_text(encoding='utf-8')),
                         {'schemaVersion':1,'command':moved})

    def test_chosen_workspace_only_applies_after_successful_explicit_save(self):
        picker=self.picker
        old=self.workspace.root
        other=old/'new-learning-workspace'
        with patch.object(app.filedialog,'askdirectory',return_value=str(other)):
            picker.choose_workspace()
        self.assertEqual(picker.workspace_path.get(),str(other))
        self.assertEqual(Path(picker.workspace_value),old)
        self.assertEqual({row['captureId'] for row in picker._page_records},{'cap-first','cap-second'})
        self.assertTrue(picker._persist_settings())
        self.assertEqual(Path(picker._settings_store.load()['workspaceDir']),old)

        picker.client=SimpleNamespace(connected=True)
        self.assertFalse(picker._persist_settings(create_workspace=True,apply_workspace=True))
        self.assertEqual(Path(picker.workspace_value),old)
        self.assertFalse(other.exists())
        picker.client=None
        self.assertTrue(picker._persist_settings(create_workspace=True,apply_workspace=True))
        self.assertEqual(Path(picker.workspace_value),other)
        self.assertEqual(Path(picker._settings_store.load()['workspaceDir']),other)
        self.assertEqual(picker._page_records,[])
        self.assertEqual(len(self.workspace.list_page_captures(self.page)),2)
        self.assertIn('原目录',picker.status.get())

    def test_compact_record_menus_note_editor_validation_save_and_cancel(self):
        picker=self.picker
        self.assertEqual([picker.records_add_menu.entrycget(index,'label') for index in (0,1)],
                         ['添加/编辑页面说明','到网页采集控件'])
        self.assertEqual([picker.records_remove_menu.entrycget(index,'label') for index in (0,1,3)],
                         ['移除选中控件','清空本页控件','移除页面说明'])
        self.assertEqual(str(picker.records_remove_menu.entrycget(3,'state')),'disabled')
        window=self.open_hidden_note_editor()
        widgets=self.descendants(window)
        field=next(widget for widget in widgets if isinstance(widget,app.tk.Text))
        save=next(widget for widget in widgets if isinstance(widget,app.ttk.Button) and widget.cget('text')=='保存说明')
        cancel=next(widget for widget in widgets if isinstance(widget,app.ttk.Button) and widget.cget('text')=='取消')
        save.invoke();self.assertIs(picker.editor_window,window)
        self.assertEqual(self.workspace.page_note(self.page),'')
        field.insert('1.0','说'*(app.MAX_PAGE_NOTE_BYTES//3+1));save.invoke()
        self.assertIs(picker.editor_window,window)
        self.assertEqual(self.workspace.page_note(self.page),'')
        field.delete('1.0','end');field.insert('1.0','查询前先选项目。\n核对订单编号和结果。')
        with patch.object(picker,'_background') as background:
            picker.export_page_task();picker.send_page_to_zcode()
            background.assert_not_called()
        save.invoke();self.root.update_idletasks()
        self.assertIsNone(picker.editor_window)
        self.assertEqual(self.workspace.page_note(self.page),'查询前先选项目。\n核对订单编号和结果。')
        self.assertIn('有说明',picker.records_heading.get())
        self.assertEqual(str(picker.records_remove_menu.entrycget(3,'state')),'normal')
        self.assertEqual(tuple(picker.record_list.cards),('cap-first','cap-second'))
        window=self.open_hidden_note_editor()
        widgets=self.descendants(window)
        field=next(widget for widget in widgets if isinstance(widget,app.tk.Text))
        field.delete('1.0','end');field.insert('1.0','这次取消')
        next(widget for widget in widgets if isinstance(widget,app.ttk.Button) and widget.cget('text')=='取消').invoke()
        self.assertIn('先选项目',self.workspace.page_note(self.page))
        self.assertEqual(self.root.state(),'withdrawn')

    def test_record_header_menus_follow_busy_state_and_note_without_controls(self):
        picker=self.picker
        self.workspace.set_page_note(self.page,'页面整体说明');picker._update_saved_status()
        for state in ('sending','exporting','closing','connecting'):
            setattr(picker,state,True);picker._controls()
            self.assertTrue(picker.records_add_button.instate(('disabled',)))
            self.assertTrue(picker.records_remove_button.instate(('disabled',)))
            for index in (0,1):self.assertEqual(str(picker.records_add_menu.entrycget(index,'state')),'disabled')
            for index in (0,1,3):self.assertEqual(str(picker.records_remove_menu.entrycget(index,'state')),'disabled')
            setattr(picker,state,False)
        picker._controls()
        with patch.object(app.messagebox,'askyesno',return_value=True):picker.records_remove_menu.invoke(1)
        self.assertFalse(picker.records_remove_button.instate(('disabled',)))
        self.assertEqual(str(picker.records_remove_menu.entrycget(0,'state')),'disabled')
        self.assertEqual(str(picker.records_remove_menu.entrycget(1,'state')),'disabled')
        self.assertEqual(str(picker.records_remove_menu.entrycget(3,'state')),'normal')
        with patch.object(app.messagebox,'askyesno',return_value=True):picker.records_remove_menu.invoke(3)
        self.assertTrue(picker.records_remove_button.instate(('disabled',)))
        self.assertEqual(self.workspace.page_note(self.page),'')

    def test_native_cards_editor_save_delete_and_unsaved_editor_barrier(self):
        picker = self.picker
        self.assertEqual(tuple(picker.record_list.cards), ('cap-first', 'cap-second'))
        picker.record_list.select('cap-first')
        before = self.workspace.load_capture('cap-first')
        bundle = self.workspace.export_page_bundle(self.page)
        snapshot = Path(bundle['bundlePath']).read_bytes()
        window = self.open_hidden_editor()
        self.assertEqual(window.state(), 'withdrawn')
        widgets = self.descendants(window)
        self.assertFalse(any(isinstance(widget, app.ttk.Checkbutton) for widget in widgets),
                         'Action selection must stay out of the record editor')
        self.assertFalse(any(isinstance(widget, app.ttk.Label) and '允许动作' in widget.cget('text')
                             for widget in widgets))
        entry = next(widget for widget in widgets if isinstance(widget, app.ttk.Entry))
        entry.delete(0, 'end')
        entry.insert(0, '订单编号')
        text_fields = [widget for widget in widgets if isinstance(widget, app.tk.Text)]
        self.assertEqual(len(text_fields), 4)
        self.assertEqual(text_fields[-1].cget('state'), 'disabled')
        for field, value in zip(text_fields[:3], ('先填写编号', '必须登录', '编号作为筛选条件')):
            field.delete('1.0', 'end')
            field.insert('1.0', value)
        with patch.object(picker, '_background') as background:
            picker.export_page_task()
            picker.send_page_to_zcode()
            background.assert_not_called()
        save = next(widget for widget in widgets
                    if isinstance(widget, app.ttk.Button) and widget.cget('text') == '保存修改')
        save.invoke()
        self.assertIsNone(picker.editor_window)
        after = self.workspace.load_capture('cap-first')
        self.assertEqual(after['annotation']['name'], '订单编号')
        self.assertEqual(after['annotation']['description'], '先填写编号')
        self.assertEqual(after['annotation']['preconditions'], '必须登录')
        self.assertEqual(after['control'], before['control'])
        self.assertEqual(after['page'], before['page'])
        self.assertEqual(after['annotation']['allowedActions'], before['annotation']['allowedActions'])
        self.root.update_idletasks()
        self.assertEqual(picker.record_list.cards['cap-first']['titleText'], '订单编号')
        self.assertIn('订单编号', picker.record_list.cards['cap-first']['title'].cget('text'))
        with patch.object(app.messagebox, 'askyesno', return_value=True):
            picker.record_list.cards['cap-first']['menu'].invoke(3)
        self.assertEqual(tuple(picker.record_list.cards), ('cap-second',))
        self.assertEqual(Path(bundle['bundlePath']).read_bytes(), snapshot)

    def test_hidden_settings_detects_only_on_click_and_handles_close_before_result(self):
        picker=self.picker
        original=app.tk.Toplevel
        def hidden(*args,**kwargs):
            window=original(*args,**kwargs);window.withdraw();return window
        workers=[]
        calls=[]
        picker._background=workers.append
        with patch.object(app.tk,'Toplevel',side_effect=hidden):
            picker.open_settings()
        self.root.update_idletasks()
        window=picker.settings_window
        self.assertEqual(window.state(),'withdrawn')
        self.assertEqual(picker.zcode_path.get(),'')
        labels=[widget.cget('text') for widget in self.descendants(window) if isinstance(widget,app.ttk.Label)]
        self.assertIn('ZCode CLI',labels)
        self.assertEqual(workers,[],'Opening settings must not auto-detect a backend')
        picker.backend_probe_button.invoke()
        self.assertTrue(picker.backend_probe_button.instate(['disabled']))
        window.destroy()
        def probe(**kwargs):
            calls.append(kwargs)
            return {'ok':True,'phase':'ready','runtimeType':'native-cli','command':['fixture-cli.exe'],
                    'cliVersion':'0.17.0','transport':'app-server-stdio','message':'无模型检测通过。'}
        with patch.dict(sys.modules,{'control_forge.zcode.zcode_diagnostics':SimpleNamespace(probe_backend=probe)}):
            workers[0]()
        picker._drain()
        self.assertEqual(calls,[{'commandPath':None,'cwd':picker.workspace_value,'timeout_seconds':12}])
        self.assertFalse(picker._backend_probe_active)
        self.assertIn('native-cli',picker.backend_probe_status.get())
        self.assertFalse(picker.sending)

    def test_settings_catalog_controls_select_real_ids_and_save_local_configuration(self):
        picker=self.picker
        original=app.tk.Toplevel
        def hidden(*args,**kwargs):
            window=original(*args,**kwargs);window.withdraw();return window
        with patch.object(app.tk,'Toplevel',side_effect=hidden):picker.open_settings()
        self.root.update_idletasks()
        picker._model_catalog_request='native-catalog-fixture'
        picker._model_catalog_active=True
        picker._show_model_catalog({'requestId':'native-catalog-fixture','scope':picker._model_scope(),
            'result':{'ok':True,'models':[{'providerId':'real-provider','modelId':'real-model',
                'label':'实际模型','providerLabel':'实际服务商','available':True}],
                'message':'已读取目录，不发模型。'}})
        provider=next(label for label,key in picker._provider_choices.items() if key=='real-provider')
        picker.model_provider_choice.set(provider)
        picker.model_provider_combo.event_generate('<<ComboboxSelected>>')
        self.root.update_idletasks()
        picker.model_combo.current(0)
        picker.model_combo.event_generate('<<ComboboxSelected>>')
        self.root.update_idletasks()
        self.assertEqual(picker._model_selection,{'providerId':'real-provider','modelId':'real-model'})
        saved=json.loads(picker._settings_store.path.read_text(encoding='utf-8'))
        self.assertEqual(saved['modelSelection'],picker._model_selection)
        self.assertNotIn('label',str(saved))
        self.assertEqual(saved['workspaceDir'],self.temporary.name)
        self.assertEqual(self.root.state(),'withdrawn')

    def test_startup_restores_local_cli_model_and_directory_with_explicit_workspace_priority(self):
        config=Path(self.temporary.name)/'persisted-choice.json'
        saved_workspace=Path(self.temporary.name)/'saved-learning'
        saved_profile=Path(self.temporary.name)/'fixed-browser-data'
        selected={'providerId':'saved-provider','modelId':'saved-model/with/slashes'}
        from control_forge.picker_settings import PickerSettings
        PickerSettings(config).save({'schemaVersion':1,'workspaceDir':str(saved_workspace),
            'zcodeCli':'saved-cli','chromeExe':'','chromeProfileDir':str(saved_profile),
            'desktopBridgeFile':'','modelSelection':selected})
        before=config.read_bytes()
        for explicit in (None,Path(self.temporary.name)/'explicit-learning'):
            window=app.tk.Toplevel(self.root);window.withdraw()
            window.after=lambda *_args,**_kwargs:None  # No timers beyond this constructor fixture.
            revived=None
            try:
                revived=app.PickerApp(window,workspace_path=explicit,settings_path=config)
                self.assertEqual(revived.zcode_path.get(),'saved-cli')
                self.assertEqual(revived._model_selection,selected)
                self.assertEqual(Path(revived.workspace_value),explicit or saved_workspace)
                self.assertEqual(Path(revived.chrome_profile_path.get()),saved_profile)
                self.assertEqual(config.read_bytes(),before,'Existing settings must not be rewritten on startup')
                self.assertFalse(saved_profile.exists())
                self.assertEqual(window.state(),'withdrawn')
                self.assertFalse(revived._model_catalog_active,'Restart must not auto-run the backend')
            finally:
                if revived:revived.closed=True
                window.destroy()

    def test_legacy_profile_is_preserved_without_moving_data_or_rewriting_old_settings(self):
        base=Path(self.temporary.name)
        legacy_workspace=base/'old-install'/'CDP-Picker-Workspace'
        legacy_profile=legacy_workspace.parent/'CDP-Chrome-Profile'
        legacy_profile.mkdir(parents=True)
        config=base/'old-settings.json'
        config.write_text(json.dumps({'schemaVersion':1,'workspaceDir':str(base),
            'chromeExe':'','zcodeCli':'','modelSelection':None}),encoding='utf-8')
        before=config.read_bytes()
        window=app.tk.Toplevel(self.root);window.withdraw()
        window.after=lambda *_args,**_kwargs:None
        revived=None
        try:
            with patch.object(app,'default_workspace',return_value=legacy_workspace):
                revived=app.PickerApp(window,settings_path=config)
            self.assertEqual(revived.chrome_profile_path.get(),'')
            self.assertEqual(config.read_bytes(),before)
            self.assertEqual(list(legacy_profile.iterdir()),[])
        finally:
            if revived:revived.closed=True
            window.destroy()

    def test_settings_probe_only_checks_browser_and_counts_http_pages(self):
        picker=self.picker
        picker.open_settings()
        picker.endpoint.set('http://localhost:9333')
        with patch.object(app,'CDPClient') as factory, patch.object(app,'launch_or_reuse') as launch, \
                patch.object(picker,'_background',side_effect=lambda fn:fn()):
            client=factory.return_value.__enter__.return_value
            client.list_pages.return_value=[{'url':'chrome://settings'},{'url':'https://example.test'}]
            picker.cdp_check_button.invoke()
            self.assertTrue(picker.chrome_open_button.instate(['disabled']))
            picker._drain()
            factory.assert_called_once_with('http://127.0.0.1:9333')
            client.connect_browser.assert_called_once_with()
            client.call.assert_called_once_with('Browser.getVersion',timeout=3)
            launch.assert_not_called()
            self.assertIn('1 个普通网页',picker.browser_feedback.get())
            self.assertFalse(picker.capture_enabled)
            client.connect_browser.side_effect=app.CDPError('private data')
            picker.cdp_check_button.invoke()
            picker._drain()
            self.assertIn('WebSocket',picker.browser_feedback.get())
            self.assertNotIn('private data',picker.browser_feedback.get())
            picker.endpoint.set('https://example.test')
            picker.cdp_check_button.invoke()
            self.assertIn('本机',picker.browser_feedback.get())
            self.assertEqual(factory.call_count,2)

    def test_settings_reuses_edited_endpoint_and_reports_visibility(self):
        picker=self.picker
        picker.open_settings()
        picker.endpoint.set('http://127.0.0.1:9333')
        picker.show_capture_orb()
        with patch.object(app,'launch_or_reuse',return_value={'status':'reused','message':'窗口未激活'}) as launch, \
                patch.object(picker,'_background',side_effect=lambda fn:fn()):
            picker.chrome_open_button.invoke()
            picker._drain()
            self.assertEqual(launch.call_args.args[0],picker.endpoint.get())
            self.assertIn('窗口未激活',picker.browser_feedback.get())
            self.assertFalse(picker.capture_enabled)

    def test_settings_exposes_separate_profile_choice_and_freezes_it_while_connected(self):
        picker=self.picker
        original=app.tk.Toplevel
        def hidden(*args,**kwargs):
            window=original(*args,**kwargs);window.withdraw();return window
        with patch.object(app.tk,'Toplevel',side_effect=hidden):picker.open_settings()
        widgets=[]
        def collect(widget):
            widgets.extend(widget.winfo_children())
            for child in widget.winfo_children():collect(child)
        collect(picker.settings_window)
        profile_entry=next(widget for widget in widgets if isinstance(widget,app.ttk.Entry)
            and str(widget.cget('textvariable'))==str(picker.chrome_profile_path))
        self.assertIn(profile_entry,picker._settings_connection_controls)
        self.assertEqual(profile_entry.get(),picker.chrome_profile_path.get())
        picker.client=SimpleNamespace(connected=True)
        picker._controls()
        self.assertTrue(profile_entry.instate(('disabled',)))
        self.assertEqual(picker.settings_window.state(),'withdrawn')
        picker.client=None

    def test_native_order_menu_freeze_and_expand_collapse_layout(self):
        picker = self.picker
        body = next(widget for widget in self.root.winfo_children() if isinstance(widget, app.ttk.Frame))
        picker._apply_fit(str(self.root))
        expanded = (body.winfo_reqwidth(), body.winfo_reqheight())
        picker.toggle_records()
        self.root.update_idletasks()
        picker._apply_fit(str(self.root))
        collapsed = (body.winfo_reqwidth(), body.winfo_reqheight())
        self.assertLess(collapsed[1], expanded[1])
        picker.toggle_records()
        picker.record_list.select('cap-second')
        picker._record_selection_changed()
        picker.record_list.cards['cap-second']['menu'].invoke(0)
        self.assertEqual(tuple(picker.record_list.cards), ('cap-second', 'cap-first'))
        self.assertTrue(picker.sequence_ordered.get())
        for state in ('sending', 'exporting', 'pending_count'):
            if state == 'pending_count':
                previous_pending = picker._pending_save_count
                picker._pending_save_count = lambda: 1
            else:
                setattr(picker, state, True)
            picker._controls()
            for widget in (list(picker.record_list.cards['cap-first']['buttons'].values())
                           + [picker.sequence_check]):
                self.assertEqual(str(widget.cget('state')), 'disabled')
            for index in (0, 1, 3):
                self.assertEqual(str(picker.record_list.cards['cap-first']['menu'].entrycget(index, 'state')),
                                 'disabled')
            if state == 'pending_count':
                picker._pending_save_count = previous_pending
            else:
                setattr(picker, state, False)
        picker._controls()
        window = self.open_hidden_editor()
        self.root.update_idletasks()
        editor_size = (window.winfo_reqwidth(), window.winfo_reqheight())
        editor_minimum = window.minsize()
        # A withdrawn Tk window may keep geometry 1x1 until its first map.
        # The configured minimum must contain the native widget request.
        self.assertGreaterEqual(editor_minimum[0], max(430, editor_size[0]))
        self.assertGreaterEqual(editor_minimum[1], max(480, editor_size[1]))
        self.assertEqual(self.root.state(), 'withdrawn')
        print('HIDDEN_TK_RECORD_LAYOUT ' + json.dumps({
            'expandedContent': expanded, 'collapsedContent': collapsed,
            'editorContent': editor_size, 'editorMinimum': editor_minimum}))

    def test_quick_editor_cancel_removes_its_idle_and_delayed_layout_callbacks(self):
        picker = self.picker
        window = self.open_hidden_editor()
        key = str(window)
        picker._queue_fit(window)
        owned = {picker._layout_jobs[key], picker._layout_delays[key]}
        pending = set(self.root.tk.splitlist(self.root.tk.call('after', 'info')))
        self.assertTrue(owned.issubset(pending))
        cancel = next(widget for widget in self.descendants(window)
                      if isinstance(widget, app.ttk.Button) and widget.cget('text') == '取消')
        cancel.invoke()
        self.assertIsNone(picker.editor_window)
        self.root.update_idletasks()
        for registry in (picker._layout_specs, picker._layout_jobs, picker._layout_delays):
            self.assertNotIn(key, registry)
        pending = set(self.root.tk.splitlist(self.root.tk.call('after', 'info')))
        self.assertFalse(owned & pending)

    def test_unordered_annotations_can_be_sent_from_the_real_button(self):
        picker = self.picker
        self.assertFalse(picker.sequence_ordered.get())
        self.assertIn('可选', picker.sequence_check.cget('text'))
        self.assertTrue(picker.send_button.instate(('!disabled',)))
        receipt = {'status': 'unknown', 'nativeAccepted': True, 'uiOpened': True,
                   'sessionId': 'sess_unordered_fixture', 'transport': 'desktop-native-bridge'}
        with patch.object(picker, '_background', side_effect=lambda action: action()), \
             patch.object(picker, '_discovered_handoff_url', return_value=self.page), \
             patch('control_forge.zcode.zcode_handoff.inspect_handoff', return_value={'canSubmit': True}), \
             patch('control_forge.zcode.zcode_handoff.ZCodeHandoff') as sender:
            sender.return_value.send.return_value = receipt
            picker.send_button.invoke()
            picker._drain()
        sender.return_value.send.assert_called_once()
        bundle = sender.return_value.send.call_args.args[0]
        payload = json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
        self.assertFalse(payload['sequence']['ordered'])
        self.assertTrue(picker.send_button.instate(('disabled',)))
        self.assertIn('已投递', picker.send_detail.get())
        self.assertIn('在ZCode查看', ''.join(picker.send_detail.get().split()))
        self.assertTrue(picker.view_zcode_button.winfo_manager())
        picker._store_record_annotation('cap-first', {'name': '新增说明', 'description': '查询当前订单'})
        self.assertFalse(picker.sequence_ordered.get())
        self.assertTrue(picker.send_button.instate(('!disabled',)))

    def test_native_send_feedback_remains_visible_and_stops_its_progress_timer(self):
        picker = self.picker
        clock = [100.0]
        picker.send_feedback = app.SendFeedback(clock=lambda: clock[0])
        picker._feedback_workspace = str(self.workspace.root)
        revision = picker._page_revision()
        picker.send_feedback.select(revision)
        self.assertTrue(picker.send_feedback.begin(revision))
        picker.sending = True
        picker._controls()
        self.root.update_idletasks()
        timer = picker._send_timer_job
        self.assertIsNotNone(timer)
        self.assertTrue(picker._send_progress_running)
        self.assertTrue(picker.send_button.instate(('disabled',)))
        self.assertEqual(str(picker.page_combo.cget('state')), 'disabled')
        clock[0] += 5
        # Simulate Tcl consuming this callback before it invokes the handler.
        self.root.after_cancel(timer)
        picker._tick_send_feedback()
        self.assertEqual(picker.send_time.get(), '5 秒')
        picker.send_feedback.complete({'status': 'registered', 'indexRegistered': True,
                                       'sessionId': 'sess_native_fixture',
                                       'responseSummary': '已收到两个控件，等待说明。'})
        picker.sending = False
        picker._controls()
        self.root.update_idletasks()
        self.assertEqual(picker.send_title.get(), '发送完成')
        self.assertTrue(picker.send_button.instate(('disabled',)))
        self.assertEqual(picker.send_button.cget('text'), '本页已发送')
        self.assertFalse(picker._send_progress_running)
        self.assertIsNone(picker._send_timer_job)
        self.assertEqual(picker.send_progress.winfo_manager(), '')
        picker.status.set('Chrome 已刷新，此消息只属于浏览器状态。')
        self.root.update_idletasks()
        self.assertEqual(picker.send_title.get(), '发送完成')
        with patch.object(app.messagebox, 'showinfo') as dialog:
            picker.open_send_receipt()
        self.assertIn('已收到两个控件', dialog.call_args.args[1])
        picker._store_record_annotation('cap-first', {'name': '新名称', 'description': '新的用途'})
        self.assertTrue(picker.send_feedback.can_send(picker._page_revision()))
        self.assertFalse(picker.send_button.instate(('disabled',)))
        self.assertFalse(picker.send_feedback.can_send(revision))
        self.assertEqual(self.root.state(), 'withdrawn')


class NativeSettingsLayoutTests(unittest.TestCase):
    def test_settings_map_at_final_position_and_keep_user_move(self):
        with tempfile.TemporaryDirectory(prefix='picker-settings-position-') as temporary:
            root=app.tk.Tk()
            root.withdraw()
            root.attributes('-alpha',0.0)
            picker=None
            try:
                settings_path=Path(temporary)/'settings.json'
                picker=app.PickerApp(root,workspace_path=Path(temporary),settings_path=settings_path)
                left,top,right,_=picker._settings_work_area()
                root.geometry(f'+{left+60}+{top+80}')
                root.deiconify()
                root.update()
                main_position=(root.winfo_x(),root.winfo_y())
                saved_settings=settings_path.read_bytes() if settings_path.exists() else None
                original=app.tk.Toplevel
                mapped=[]
                def transparent(*args,**kwargs):
                    window=original(*args,**kwargs)
                    window.attributes('-alpha',0.0)
                    def record_map(event):
                        if event.widget is window:mapped.append((window.winfo_x(),window.winfo_y()))
                    window.bind('<Map>',record_map,add='+')
                    return window
                with patch.object(app.tk,'Toplevel',side_effect=transparent):
                    picker.open_settings()
                    root.update()
                    window=picker.settings_window
                    self.assertTrue(window.winfo_ismapped())
                    self.assertEqual(mapped,[(window.winfo_x(),window.winfo_y())])
                    initial_width=window.winfo_width()
                    if right-main_position[0]>root.winfo_width()+initial_width+picker._dip(20):
                        self.assertGreater(window.winfo_x(),main_position[0]+root.winfo_width())
                    moved=(left+max(0,(right-left-initial_width)//2),top+25)
                    window.geometry(f'+{moved[0]}+{moved[1]}')
                    root.update()
                    self.assertEqual((window.winfo_x(),window.winfo_y()),moved)
                    body=picker._layout_specs[str(window)][1]
                    tabs=next(widget for widget in body.winfo_children() if isinstance(widget,app.ttk.Notebook))
                    for index in (1,2,0,1):
                        tabs.select(index)
                        root.update()
                        self.assertEqual((window.winfo_x(),window.winfo_y()),moved)
                    picker.desktop_status.set('已连接。\n学习空间：C:/'+('workspace目录/'*26))
                    picker._queue_fit(window)
                    root.update()
                    self.assertEqual(window.winfo_width(),initial_width)
                    self.assertEqual((window.winfo_x(),window.winfo_y()),moved)
                    self.assertEqual((root.winfo_x(),root.winfo_y()),main_position)
                    picker.open_settings()
                    self.assertIs(picker.settings_window,window)
                    window.destroy()
                    picker.open_settings()
                    root.update()
                    reopened=picker.settings_window
                    self.assertEqual(mapped[-1],moved)
                    self.assertEqual((reopened.winfo_x(),reopened.winfo_y()),moved)
                    self.assertEqual(settings_path.read_bytes() if settings_path.exists() else None,saved_settings)
            finally:
                if picker is not None:
                    picker.closed=True
                    for specification in list(picker._layout_specs.values()):
                        picker._forget_window_layout(specification[0])
                for callback in root.tk.splitlist(root.tk.call('after','info')):
                    root.tk.call('after','cancel',callback)
                root.destroy()


class HiddenTkPaletteDpiTests(unittest.TestCase):
    def test_main_palette_tools_and_height_at_five_dpi_scales(self):
        evidence = []
        for ratio in (1, 1.25, 1.5, 1.75, 2):
            with self.subTest(dpi=round(ratio * 100)), tempfile.TemporaryDirectory(prefix='picker-palette-dpi-') as temporary:
                root = app.tk.Tk()
                root.withdraw()
                original_scaling = float(root.tk.call('tk', 'scaling'))
                root.tk.call('tk', 'scaling', 96 / 72 * ratio)
                picker = None
                try:
                    picker = app.PickerApp(root, workspace_path=Path(temporary),settings_path=Path(temporary)/'local-settings.json')
                    workspace = picker._workspace()
                    page = 'https://example.test/orders'
                    for capture_id in ('cap-long', 'cap-next'):
                        card = AppRecordTests.card(capture_id, page, '核对当前订单与客户状态的业务查询按钮名称' * 4)
                        card['annotation']['description'] = '先填入业务编号，再核对本项控件对应的页面位置、用途以及预期结果。' * 30
                        workspace.save_capture(card)
                    workspace.set_page_note(page,'本页查询前先核对当前项目。')
                    picker.pages = [{'id': 'fixture', 'url': page}]
                    picker.page_combo.configure(values=('虚构订单页',))
                    picker.page_combo.current(0)
                    body = picker._layout_specs[str(root)][1]
                    # Give the withdrawn host real allocation; never map it.
                    body.pack_forget()
                    body.place(x=0, y=0, width=picker.palette_width, height=root.winfo_screenheight())
                    picker.reload_records()
                    root.update_idletasks()
                    picker._apply_fit(str(root))
                    root.update_idletasks()
                    self.assertEqual(root.state(), 'withdrawn')
                    self.assertEqual(tuple(picker.record_list.cards), ('cap-long', 'cap-next'))
                    toolbar = picker.launch_button.master
                    actions = picker.connect_button.master
                    top_buttons = [widget for widget in toolbar.winfo_children()
                                   if isinstance(widget, app.ttk.Button)]
                    top_buttons.sort(key=lambda widget: widget.winfo_x())
                    self.assertEqual([button.cget('text') for button in top_buttons],
                                     ['启动 Chrome', '刷新', '记录', '日志'])
                    self.assertLess(toolbar.winfo_rooty(), picker.page_combo.winfo_rooty())
                    self.assertLess(picker.page_combo.winfo_rooty(), actions.winfo_rooty())
                    for row, buttons in ((toolbar, top_buttons),
                                         (actions, [picker.connect_button, picker.disconnect_button]),
                                         (picker.records_add_button.master,[picker.records_add_button,picker.records_remove_button,picker.records_toggle])):
                        boxes = []
                        for button in buttons:
                            x = button.winfo_rootx() - row.winfo_rootx()
                            y = button.winfo_rooty() - row.winfo_rooty()
                            box = (x, y, x + button.winfo_width(), y + button.winfo_height())
                            self.assertGreater(button.winfo_width(), 1)
                            self.assertGreaterEqual(box[0], 0)
                            self.assertGreaterEqual(box[1], 0)
                            self.assertLessEqual(box[2], row.winfo_width())
                            self.assertLessEqual(box[3], row.winfo_height())
                            boxes.append(box)
                        for index, left in enumerate(boxes):
                            for right in boxes[index + 1:]:
                                overlap = (min(left[2], right[2]) > max(left[0], right[0])
                                           and min(left[3], right[3]) > max(left[1], right[1]))
                                self.assertFalse(overlap, boxes)
                        self.assertLessEqual(row.winfo_rootx() - body.winfo_rootx() + row.winfo_width(), body.winfo_width())
                    heading=picker.records_heading_label
                    heading_font=app.tkfont.Font(root=root,font=heading.cget('font'))
                    self.assertLessEqual(heading_font.measure(picker.records_heading.get())+4,heading.winfo_width())
                    self.assertIn('有说明',picker.records_heading.get())
                    expanded_height = body.winfo_reqheight()
                    safe_height = root.winfo_screenheight() - picker._dip(90)
                    self.assertLessEqual(expanded_height, safe_height)
                    self.assertLessEqual(root.minsize()[1], safe_height)
                    picker.toggle_records()
                    root.update_idletasks()
                    picker._apply_fit(str(root))
                    collapsed_height = body.winfo_reqheight()
                    self.assertLess(collapsed_height, expanded_height)
                    original=app.tk.Toplevel
                    def hidden(*args,**kwargs):
                        window=original(*args,**kwargs);window.withdraw();return window
                    with patch.object(app.tk,'Toplevel',side_effect=hidden):picker.open_settings()
                    settings_width=picker.settings_window.minsize()[0]
                    picker.desktop_status.set('已连接 ZCode 桌面；学习空间：'+str(Path(temporary)/('native-learning/'*6)))
                    picker._apply_fit(str(picker.settings_window));root.update_idletasks()
                    settings_body=picker._layout_specs[str(picker.settings_window)][1]
                    self.assertEqual(picker.settings_window.minsize()[0],settings_width,'Long status must not expand settings width')
                    self.assertLessEqual(settings_body.winfo_reqheight(),safe_height,'Settings footer must fit the usable screen')
                    self.assertEqual(picker.settings_window.state(),'withdrawn')
                    picker.settings_window.destroy()
                    picker.send_feedback.begin(picker._page_revision())
                    picker.send_feedback.progress('native-processing','本轮处理中。',details={
                        'transport':'desktop-native-bridge','nativeAccepted':True,'sessionId':'sess_dpi_navigation','uiOpened':True})
                    picker.sending=True;picker._controls();root.update_idletasks();picker._apply_fit(str(root));root.update_idletasks()
                    row=picker.receipt_button.master
                    self.assertEqual(picker.receipt_button.winfo_y(),picker.view_zcode_button.winfo_y())
                    self.assertLessEqual(picker.view_zcode_button.winfo_x()+picker.view_zcode_button.winfo_width(),row.winfo_width())
                    self.assertLessEqual(row.winfo_reqwidth(),picker.palette_width)
                    self.assertLessEqual(body.winfo_reqheight(),safe_height)
                    picker.send_feedback.complete({'status':'completed','transport':'desktop-native-bridge','nativeAccepted':True,
                        'nativeCompleted':True,'sessionId':'sess_dpi_navigation','uiOpened':True})
                    picker.sending=False;picker._controls()
                    evidence.append({'dpi': round(ratio * 100), 'width': picker.palette_width,
                                     'expanded': expanded_height, 'collapsed': collapsed_height,
                                     'screenLimit': safe_height, 'viewport': picker.record_list.viewport_height()})
                finally:
                    if picker is not None:
                        picker.closed = True
                        for specification in list(picker._layout_specs.values()):
                            picker._forget_window_layout(specification[0])
                    for callback in root.tk.splitlist(root.tk.call('after', 'info')):
                        root.tk.call('after', 'cancel', callback)
                    root.tk.call('tk', 'scaling', original_scaling)
                    root.destroy()
        print('HIDDEN_PALETTE_DPI ' + json.dumps(evidence))


if __name__ == '__main__':
    unittest.main()
