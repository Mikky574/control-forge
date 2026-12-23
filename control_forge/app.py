"""Native desktop control picker. Connect only after an explicit user action."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import shutil
import sys
import threading
import tkinter as tk
from tkinter import font as tkfont
from tkinter import filedialog, messagebox, ttk
from urllib.parse import urlsplit
import uuid

from control_forge.browser.cdp_client import CDPClient, CDPError
from control_forge.browser.frame_picker import FramePicker
from control_forge.browser.cross_tab_session import BrowserTargetWatcher, CrossTabSession, is_ordinary_http_url
from control_forge.workspace import Workspace, atomic_write, page_identity, page_note_for_bundle, safe_url, sanitize_text, _bundle_capture, learning_task_intent, MAX_PAGE_NOTE_BYTES
from control_forge.browser.browser_launcher import DEFAULT_CDP_ENDPOINT, launch_or_reuse, optional_chrome_directory, normalize_cdp_endpoint, BrowserLaunchError
from control_forge.capture_list import CaptureList, _two_line_summary
from control_forge.paths import RESOURCE_ROOT, SOURCE_ROOT, installation_dir
from control_forge.send_feedback import SendFeedback
from control_forge.session_learning import export_session_bundle, portable_session, session_events
from control_forge.picker_settings import (PickerSettings, SettingsError, clean_settings,
                             recommended_chrome_profile, recommended_workspace, validate_model)


RESOURCE_DIR = RESOURCE_ROOT
BROWSER_SCRIPTS = RESOURCE_DIR / 'control_forge' / 'browser'
SCRIPT = BROWSER_SCRIPTS / 'page_picker.js'
ICON = RESOURCE_DIR / 'assets' / 'app-icon.ico'
VERSION = '1.1.1'
BINDING = '__cdpControlPickerSave'
STOP_BINDING = '__cdpControlPickerStopped'
JEV_STATE_BINDING = '__cdpControlPickerJevState'
DISABLE_PICKER = ('window.__CDP_PICKER_AUTO_ENABLE__ = false; window.__CDP_PICKER_AUTO_JEV__ = false; window.__CDP_PICKER_STOP_TICKET__ = null; '
                  'window.__cdpControlPicker && window.__cdpControlPicker.disable()')
SAVE_WAIT_MESSAGE = '正在保存标注，完成后再发送。'


def skill_source():
    bundled = RESOURCE_DIR / 'skills' / 'cdp-page-contract'
    return bundled if bundled.is_dir() else SOURCE_ROOT / 'skills' / 'cdp-page-contract'


def default_workspace():
    parent = installation_dir() if getattr(sys, 'frozen', False) else SOURCE_ROOT / '.local'
    return parent / 'CDP-Picker-Workspace'


def default_zcode_path():
    return ''  # Resolve the installed/PATH CLI only when explicitly requested.


def cdp_runtime_command():
    command = [str(Path(sys.executable).resolve())]
    if not getattr(sys, 'frozen', False):
        command.append(str(SOURCE_ROOT / 'app.py'))
    return command


def identity(url):
    parsed = urlsplit(url)
    return parsed.scheme, parsed.netloc, parsed.path


def _read_jev_rules(picker):
    try:
        store=getattr(picker,'_settings_store',None)
        path=store.path.with_name('jev-rules.json') if store is not None else None
        if path and path.is_file() and path.stat().st_size<=65536:
            rules=json.loads(path.read_text(encoding='utf-8'))
            if isinstance(rules,dict):return rules
    except (OSError,ValueError,TypeError):
        pass
    return None


class PickerApp:
    def __init__(self, root, workspace_path=None, endpoint=None, *, settings_path=None):
        self.root=root
        self._settings_store=PickerSettings(settings_path)
        self._settings_warning=''
        self._settings_load_failed=False
        try:saved=self._settings_store.load()
        except SettingsError as error:
            saved={'schemaVersion':1,'workspaceDir':'','zcodeCli':'','chromeExe':'','modelSelection':None}
            self._settings_warning=str(error)
            self._settings_load_failed=True
        selected_workspace=PickerSettings.choose_workspace(workspace_path,saved.get('workspaceDir'),default_workspace())
        self._browser_settings_baseline=None if self._settings_load_failed else PickerSettings.browser_values(saved)
        self._browser_settings_pending=None
        self._endpoint_override=endpoint
        if workspace_path is None and not saved.get('workspaceDir') and not default_workspace().is_dir():
            try:selected_workspace.mkdir(parents=True,exist_ok=True)
            except OSError:self._settings_warning='推荐学习目录暂不可用，请在设置中选择可写目录。'
        self.events=queue.Queue()
        self.client=None
        self.pages=[]
        self._pages_endpoint=None
        self.current_target=None
        self.current_identity=None
        self._main_frame_id=None
        self.capture_enabled=False
        self.init_script_id=None
        self._capture_mode_lock=threading.Lock()
        self._capture_stop_ticket=None
        self._page_stop_pending=False
        self._page_stop_ready=None
        self.records={}
        self.closed=False
        self.closing=False
        self.connecting=False
        self.busy=False
        self.connection_generation=0
        self.settings_window=None
        self.editor_window=None
        self._page_records=[]
        self._records_expanded=True
        self._refresh_selected_id=None
        self._drag_origin=None
        self._log_lock=threading.Lock()
        self._save_lock=threading.RLock()
        self._workspace_lock=threading.RLock()
        self._prepared_workspaces=set()
        self._pending_saves={}
        self._save_barriers={}
        self.exporting=False
        self.sending=False
        self._send_runs={}
        self._backend_probe_active=False
        self._backend_probe_request=None
        self._model_catalog_active=False
        self._model_catalog_request=None
        self._model_catalog_scope=None
        self._models=[]
        self._model_selection=saved.get('modelSelection')
        self._desktop_connection_active=False
        self._desktop_connection_request=None
        self._desktop_health={}
        self._bridge_install_active=False
        self._bridge_install_request=None
        self._open_session_active=False
        self._open_session_request=None
        self._layout_specs={}
        self._layout_jobs={}
        self._layout_delays={}
        self._layout_busy=set()
        self._send_timer_job=None
        self._send_progress_running=False
        self._cross_tab_session=None
        self._recording_endpoint=None
        self._last_capture_session=None
        self._target_watcher=None
        self._cross_tab_following=False
        self.capture_mode='web'
        self._hover_highlight=False
        self._mode_highlight={'web':False,'win':True}
        self._win_picker_window=None
        self._win_recent_target=None
        self._pending_cross_tab_follow=None
        self.endpoint=tk.StringVar(value=endpoint or saved.get('cdpEndpoint') or DEFAULT_CDP_ENDPOINT)
        self.workspace_path=tk.StringVar(value=str(selected_workspace))
        self.workspace_value=self.workspace_path.get()
        self.page_choice=tk.StringVar(value='先刷新，再选择目标网页')
        self.chrome_path=tk.StringVar(value=saved.get('chromeExe',''))
        self.chrome_profile_path=tk.StringVar(value=saved.get('chromeProfileDir',''))
        self._browser_settings_original=self._browser_form_values()
        self.zcode_path=tk.StringVar(value=saved.get('zcodeCli') or str(default_zcode_path()))
        self.desktop_bridge_path=tk.StringVar(value=saved.get('desktopBridgeFile',''))
        self.desktop_status=tk.StringVar(value='尚未连接 ZCode 桌面；CLI 检测不代表桌面已接入。')
        self.backend_probe_status=tk.StringVar(value='尚未检测；检测只检查版本与后台连接，不调用模型。')
        self.model_provider_choice=tk.StringVar(value=(self._model_selection or {}).get('providerId','跟随后端当前模型'))
        self.model_choice=tk.StringVar(value=(self._model_selection or {}).get('modelId',''))
        self.model_catalog_status=tk.StringVar(value='从 ZCode 桌面读取 Composer 模型目录，不创建会话或发送模型请求。')
        self.status=tk.StringVar(value='在专用 Chrome 登录网站，再刷新并选页。')
        self.capture_status=tk.StringVar(value='采集未开启')
        self.saved_status=tk.StringVar(value='选页后显示本页已保存标注')
        self.records_heading=tk.StringVar(value='本页控件')
        self.sequence_ordered=tk.BooleanVar(value=False)
        self.block_sensitive_capture=tk.BooleanVar(value=bool(saved.get('blockSensitiveCapture',True)))
        self.send_title=tk.StringVar(value='等待发送')
        self.send_detail=tk.StringVar(value='进度和完成结果会保留在这里。')
        self.send_time=tk.StringVar(value='')
        self._build()
        for variable in (self.status,self.saved_status):
            variable.trace_add('write',lambda *_:self._queue_fit())
        self.root.protocol('WM_DELETE_WINDOW',self.on_close)
        self.root.after(100,self._drain)
        self._log('小浮窗已就绪；只有点击发送时才运行 ZCode 任务并登记到项目。')
        if self._settings_warning:self.status.set(self._settings_warning)
        elif not self._settings_store.path.exists():
            self._persist_settings()
        if (Path(self.workspace_value)/'captures').is_dir(): self.reload_records()

    def _build(self):
        r=self.root
        r.title(f'ControlForge 控件工坊 · {VERSION}')
        self.icon_applied=False
        if ICON.is_file():
            try:
                r.iconbitmap(str(ICON));self.icon_applied=True
            except tk.TclError:
                image_path=ICON.with_suffix('.png')
                if image_path.is_file():
                    self.icon_image=tk.PhotoImage(file=str(image_path));r.iconphoto(True,self.icon_image);self.icon_applied=True
        self.ui_font=tkfont.Font(root=r,family='Microsoft YaHei UI',size=9)
        self.heading_font=tkfont.Font(root=r,family='Microsoft YaHei UI',size=10,weight='bold')
        self._ui_scale=max(0.8,self.ui_font.metrics('linespace')/17)
        self.palette_width=self._dip(280)
        r.geometry(f'{self.palette_width}x{self._dip(210)}');r.minsize(self.palette_width,self._dip(210));r.resizable(False,False);r.attributes('-topmost',True)
        r.configure(background='#f5f7fa')
        style=ttk.Style(r);style.theme_use('clam')
        style.configure('.',font=self.ui_font,background='#f5f7fa',foreground='#142139')
        style.configure('TButton',padding=(self._dip(8),self._dip(4)),background='#ffffff',bordercolor='#dce3ec')
        style.map('TButton',background=[('active','#eaf1fc')])
        style.configure('Small.TButton',padding=(self._dip(6),self._dip(3)))
        style.configure('Quiet.TButton',padding=(self._dip(5),self._dip(3)),relief='flat',borderwidth=0,background='#f5f7fa',foreground='#526780')
        style.map('Quiet.TButton',background=[('active','#e9eef5')])
        style.configure('Primary.TButton',background='#175bd7',foreground='#ffffff',bordercolor='#175bd7')
        style.map('Primary.TButton',background=[('active','#104cb8'),('disabled','#a8bddf')],foreground=[('disabled','#ffffff')])
        style.configure('TEntry',padding=5,fieldbackground='#ffffff')
        style.configure('TCombobox',padding=3,fieldbackground='#ffffff')
        body=ttk.Frame(r,padding=(self._dip(10),self._dip(8)));body.pack(fill='both',expand=True);body.columnconfigure(0,weight=1)
        header=ttk.Frame(body);header.grid(row=0,column=0,sticky='ew')
        self.heading_label=ttk.Label(header,text='⋮⋮  网页控件采集',font=self.heading_font,cursor='fleur');self.heading_label.pack(side='left')
        for widget in (header,self.heading_label):
            widget.bind('<ButtonPress-1>',self._drag_start);widget.bind('<B1-Motion>',self._drag_move)
        self.settings_button=ttk.Button(header,text='设置',width=4,style='Quiet.TButton',command=self.open_settings);self.settings_button.pack(side='right')
        self.orb_button=ttk.Button(header,text='收起',width=4,style='Quiet.TButton',command=r.withdraw)
        self.mode_button=ttk.Button(header,text='Win模式',width=6,style='Quiet.TButton',command=self.toggle_capture_mode);self.mode_button.pack(side='right',padx=(0,self._dip(2)))
        self.page_combo=ttk.Combobox(body,state='readonly',textvariable=self.page_choice,width=1);self.page_combo.grid(row=2,column=0,sticky='ew',pady=(self._dip(6),0))
        self.page_combo.bind('<<ComboboxSelected>>',lambda _event:self._update_saved_status())
        tools=ttk.Frame(body);tools.grid(row=1,column=0,sticky='ew',pady=(self._dip(6),0))
        self.launch_button=ttk.Button(tools,text='启动 Chrome',width=0,style='Small.TButton',command=self.launch_browser);self.launch_button.pack(side='left')
        self.refresh_button=ttk.Button(tools,text='刷新',width=4,style='Quiet.TButton',command=self.refresh_pages);self.refresh_button.pack(side='left',padx=(self._dip(4),0))
        ttk.Button(tools,text='日志',width=4,style='Quiet.TButton',command=self.open_log).pack(side='right')
        ttk.Button(tools,text='记录',width=4,style='Quiet.TButton',command=self.open_record_folder).pack(side='right')
        actions=ttk.Frame(body);actions.grid(row=3,column=0,sticky='ew',pady=(self._dip(6),0));actions.columnconfigure(0,weight=1)
        self.connect_button=ttk.Button(actions,text='连接并开启采集',width=0,style='Primary.TButton',command=self.connect_and_capture);self.connect_button.grid(row=0,column=0,sticky='ew')
        self.disconnect_button=ttk.Button(actions,text='关闭',width=4,style='Quiet.TButton',command=self.disconnect,state='disabled');self.disconnect_button.grid(row=0,column=1,padx=(self._dip(5),0))
        self.capture_button=self.connect_button
        self.status_label=tk.Label(body,textvariable=self.status,bg='#f5f7fa',fg='#6b7a90',font=self.ui_font,wraplength=self.palette_width-self._dip(24),justify='left',anchor='w');self.status_label.grid(row=4,column=0,sticky='ew',pady=(self._dip(6),0))
        records_header=ttk.Frame(body);records_header.grid(row=5,column=0,sticky='ew',pady=(self._dip(9),self._dip(5)));records_header.columnconfigure(0,weight=1)
        self.records_heading_label=ttk.Label(records_header,textvariable=self.records_heading,font=(self.ui_font.actual('family'),9,'bold'),width=1,anchor='w');self.records_heading_label.grid(row=0,column=0,sticky='ew')
        self.records_add_button=ttk.Button(records_header,text='+',width=2,style='Quiet.TButton',command=self.show_records_add_menu);self.records_add_button.grid(row=0,column=1)
        self.records_remove_button=ttk.Button(records_header,text='−',width=2,style='Quiet.TButton',command=self.show_records_remove_menu);self.records_remove_button.grid(row=0,column=2)
        self.records_toggle=ttk.Button(records_header,text='收起',width=4,style='Quiet.TButton',command=self.toggle_records);self.records_toggle.grid(row=0,column=3)
        self.records_add_menu=tk.Menu(r,tearoff=False)
        self.records_add_menu.add_command(label='添加/编辑页面说明',command=self.edit_page_note)
        self.records_add_menu.add_command(label='到网页采集控件',command=self.collect_page_controls)
        self.records_remove_menu=tk.Menu(r,tearoff=False)
        self.records_remove_menu.add_command(label='移除选中控件',command=self.delete_selected_record)
        self.records_remove_menu.add_command(label='清空本页控件',command=self.clear_page_controls)
        self.records_remove_menu.add_separator()
        self.records_remove_menu.add_command(label='移除页面说明',command=self.remove_page_note)
        self.records_panel=ttk.Frame(body);self.records_panel.grid(row=6,column=0,sticky='ew');self.records_panel.columnconfigure(0,weight=1)
        self.record_list=CaptureList(self.records_panel,on_select=self._select_record,on_edit=self._edit_record,on_delete=self._delete_record,on_move=self._move_record,sanitizer=self._safe_text)
        self.record_list.grid(row=0,column=0,sticky='ew')
        self.sequence_check=ttk.Checkbutton(self.records_panel,text='按此顺序操作（可选）',variable=self.sequence_ordered,command=self.save_sequence_declaration);self.sequence_check.grid(row=1,column=0,sticky='w',pady=(self._dip(7),0))
        self.send_panel=ttk.Frame(body,padding=(0,self._dip(6)));self.send_panel.grid(row=7,column=0,sticky='ew',pady=(self._dip(5),0));self.send_panel.columnconfigure(0,weight=1)
        send_header=ttk.Frame(self.send_panel);send_header.grid(row=0,column=0,sticky='ew')
        self.send_title_label=ttk.Label(send_header,textvariable=self.send_title,font=(self.ui_font.actual('family'),9,'bold'),foreground='#175bd7');self.send_title_label.pack(side='left')
        ttk.Label(send_header,textvariable=self.send_time,foreground='#6b7a90').pack(side='right')
        self.send_progress=ttk.Progressbar(self.send_panel,mode='indeterminate',length=1);self.send_progress.grid(row=1,column=0,sticky='ew',pady=(self._dip(4),0));self.send_progress.grid_remove()
        self.send_detail_label=ttk.Label(self.send_panel,textvariable=self.send_detail,foreground='#526780',wraplength=self.palette_width-self._dip(24),justify='left');self.send_detail_label.grid(row=2,column=0,sticky='ew',pady=(self._dip(4),0))
        receipt_actions=ttk.Frame(self.send_panel);receipt_actions.grid(row=3,column=0,sticky='ew')
        self.receipt_button=ttk.Button(receipt_actions,text='查看发送回执',width=0,style='Quiet.TButton',command=self.open_send_receipt);self.receipt_button.grid(row=0,column=0,sticky='w');self.receipt_button.grid_remove()
        self.view_zcode_button=ttk.Button(receipt_actions,text='在 ZCode 查看',width=0,style='Quiet.TButton',command=self.view_zcode_session);self.view_zcode_button.grid(row=0,column=1,sticky='w',padx=(self._dip(5),0));self.view_zcode_button.grid_remove()
        footer=ttk.Frame(body);footer.grid(row=8,column=0,sticky='ew',pady=(self._dip(5),0));footer.columnconfigure(0,weight=1)
        self.send_button=ttk.Button(footer,text='交给 ZCode 学习',style='Primary.TButton',command=self.send_page_to_zcode);self.send_button.grid(row=0,column=0,sticky='ew')
        self.export_button=ttk.Button(footer,text='复制交接说明',width=0,style='Quiet.TButton',command=self.export_page_task);self.export_button.grid(row=0,column=1,padx=(self._dip(5),0),sticky='e')
        # Kept off-layout for backend compatibility; the actual field opens in Settings.
        self.endpoint_entry=ttk.Entry(r,textvariable=self.endpoint)
        self._fit_window(r,body,self.palette_width,self._dip(210),wraps=(self.status_label,self.send_detail_label))
        self._record_selection_changed()
        self._render_send_feedback()

    def _dip(self,value):
        return max(1,round(value*self._ui_scale))

    def show_capture_orb(self):
        from control_forge.desktop.capture_orb import CaptureOrb
        self.root.withdraw()
        self._orb = CaptureOrb(
            self.root, self._dip, toggle_capture=self._toggle_orb_capture,
            toggle_highlight=self._toggle_orb_highlight, select_mode=self._select_orb_mode,
            launch_browser=self._launch_orb_browser, open_settings=self.open_settings,
            edit_annotation=self.edit_selected_record, submit=self._submit_orb_session,
            open_session=self.view_zcode_session, quit_app=self.on_close,
            open_freecall=self.open_freecall,
        )
        self.status.set('开启后自动记录 Chrome 中的操作。')
        self._sync_capture_orb()

    def open_freecall(self):
        from control_forge.desktop.freecall_panel import FreecallPanel
        self._orb.hide_panel()
        panel = getattr(self, '_freecall', None)
        if not panel or not panel.window.winfo_exists():
            panel = self._freecall = FreecallPanel(self.root, self._dip, self._orb, self.zcode_path)
        panel.show()

    def _launch_orb_browser(self):
        self.launch_browser()
        self._sync_capture_orb()

    def _submit_orb_session(self):
        self.send_page_to_zcode()
        self._sync_capture_orb()

    def _select_orb_mode(self, mode):
        if mode == self.capture_mode:
            return
        if self.capture_enabled or self._win_picker_window:
            self.status.set('停止采集后可以切换模式。')
            self._sync_capture_orb()
            return
        if (self.connecting or self.sending or self.exporting or self.closing or self._pending_save_count()
                or getattr(self,'_browser_launch_active',False)):
            self.status.set('请等待当前操作完成后再切换模式。')
            self._sync_capture_orb()
            return
        if getattr(self,'_page_stop_pending',False) or self.client and self.client.connected:
            self._orb_mode_next=mode
            if not getattr(self,'_page_stop_pending',False):
                self.disconnect()
            return
        self.toggle_capture_mode()
        if self.capture_mode == 'web':
            self.status.set('开启后自动记录 Chrome 中的操作。')
            self._sync_capture_orb()

    def _toggle_orb_capture(self):
        if self.capture_mode == 'win':
            if self._win_picker_window:
                self.disconnect()
            else:
                self.page_combo.current(0)
                self.connect_and_capture()
        elif getattr(self,'_browser_recorder',None):
            self._stop_browser_recording()
        else:
            self._start_browser_recording()
        self._sync_capture_orb()

    def _browser_action_busy(self):
        return bool(getattr(self,'_browser_launch_active',False) or getattr(self,'_cdp_check_active',False))

    def _start_browser_recording(self):
        from control_forge.browser.browser_recording import BrowserRecording
        if self._browser_action_busy() or self.connecting or self.closing or self.sending or self.exporting or not self._reload_browser_settings():
            return
        endpoint=self.endpoint.get().strip()
        self._browser_recording_needs_chrome=False
        options={
            '__CDP_PICKER_AUTO_ENABLE__':True,
            '__CDP_PICKER_AUTO_JEV__':True,
            '__CDP_PICKER_JEV_CLICKS_ONLY__':True,
            '__CDP_PICKER_RECORD_INPUT_INTENT__':True,
            '__CDP_PICKER_HIDE_BANNER__':True,
            '__CDP_PICKER_HOVER_HIGHLIGHT__':self._hover_highlight,
            '__CDP_PICKER_BLOCK_SENSITIVE__':self.block_sensitive_capture.get(),
            '__CDP_PICKER_JEV_RULES__':_read_jev_rules(self),
        }
        recorder=BrowserRecording(
            endpoint,SCRIPT.read_text(encoding='utf-8'),options,
            save=lambda payload,context,client,target,session,frame:self._save_binding(
                payload,context,frame=frame,source=(client,target,session)),
            changed=lambda:self.events.put(('browser-recording-event',recorder)),
            error=lambda message,disconnected=False:self.events.put(
                ('browser-recording-disconnected' if disconnected else 'browser-recording-warning',(recorder,message))),
        )
        self._browser_recorder=recorder
        self.connecting=True
        self.status.set('正在连接专用 Chrome…')
        self._controls()
        def start():
            try:recorder.start()
            except Exception as error:
                self.events.put(('browser-recording-failed',(recorder,type(error).__name__)))
            else:self.events.put(('browser-recording-started',recorder))
        self._background(start)

    def _finish_browser_recording(self,recorder):
        snapshot=recorder.finish()
        if snapshot is not None:
            snapshot=portable_session(snapshot,recorder.endpoint)
            self._archive_capture_session(snapshot,recorder.endpoint)
        self.events.put(('browser-recording-stopped',recorder))
        return snapshot

    def _stop_browser_recording(self):
        recorder=getattr(self,'_browser_recorder',None)
        if recorder is None or self.connecting:
            return
        self.connecting=True
        self.status.set('正在保存本次 Chrome 采集…')
        self._controls()
        self._background(lambda:self._finish_browser_recording(recorder))

    def _sync_capture_orb(self):
        orb = getattr(self, '_orb', None)
        if orb is None:
            return
        is_win = self.capture_mode == 'win'
        active = bool(self._win_picker_window) if is_win else self.capture_enabled
        recording=self._capture_session_for_handoff() if not is_win else None
        recorded=session_events(recording) if recording is not None else ()
        has_records=bool(recorded) if recording is not None else bool(self._page_records)
        items=([self.records[row['captureId']] for row in recorded if row['captureId'] in self.records]
               if recording is not None else self._page_records)
        names=tuple((item['captureId'],self._safe_text((item.get('annotation') or {}).get('name') or '未命名标注',70))
                    for item in items)
        feedback=self._send_state().view()
        receipt=''
        if not is_win and feedback['phase']!='idle':
            receipt=feedback['title']
            if feedback['active']:
                receipt+=f' · {feedback["elapsed"]} 秒'
        orb.set_state(
            active=active, busy=self._browser_action_busy() or self.connecting or self.closing or self.sending or self.exporting or self._page_stop_pending or bool(self._pending_save_count()),
            highlight=self._hover_highlight, mode=self.capture_mode,
            needs_browser=getattr(self,'_browser_recording_needs_chrome',False), launching=getattr(self,'_browser_launch_active',False),
            can_submit=not is_win and has_records and not feedback['blocked'],
            can_open_session=not is_win and not self._open_session_active and SendFeedback._native_accepted(feedback['result']),
            status=self._safe_text(self.status.get(),90), receipt=receipt, annotations=names,
        )

    def _toggle_orb_highlight(self, enabled):
        self._hover_highlight = enabled
        self._mode_highlight[self.capture_mode] = enabled
        if self._win_picker_window:
            self._win_picker_window.set_hover_highlight(enabled)
        recorder=getattr(self,'_browser_recorder',None)
        if recorder is not None:
            threading.Thread(target=recorder.set_preview,args=(enabled,),daemon=True).start()
        elif self.capture_enabled and self.client and self.client.connected:
            self._push_web_highlight(self.client, self.connection_generation)
        active = bool(self._win_picker_window) or self.capture_enabled
        if enabled:
            self.status.set('高亮已开启 · 悬停查看控件边框。' if active else '高亮已开启 · 开始采集后显示边框。')
        else:
            self.status.set('高亮已关闭 · Alt＋右键仍可标注。' if active else '高亮已关闭。')
        self._sync_capture_orb()

    def _push_web_highlight(self, client, generation):
        def apply():
            with self._capture_mode_lock:
                if client is not self.client or generation != self.connection_generation:
                    return
                flag = 'true' if self._hover_highlight else 'false'
                expression = f'window.__cdpControlPicker?.setHoverHighlight({flag})'
                try:
                    client.call('Runtime.evaluate', {'expression':expression, 'returnByValue':True}, timeout=2)
                    if frames := getattr(client,'frame_picker',None):
                        frames.evaluate(expression)
                except CDPError:
                    pass
        threading.Thread(target=apply, daemon=True).start()

    def _fit_window(self,window,body,min_width,min_height,wraps=()):
        # Fonts and native DPI metrics may settle after the first geometry pass.
        # Refit on map/theme/configure and text changes rather than fixing pixels.
        key=str(window)
        self._layout_specs[key]=(window,body,min_width,min_height,tuple(wraps))
        window.bind('<Map>',lambda event:self._queue_fit(window) if event.widget is window else None,add='+')
        window.bind('<Configure>',lambda event:self._queue_fit(window) if event.widget is window else None,add='+')
        window.bind('<Destroy>',lambda event:self._forget_window_layout(window) if event.widget is window else None,add='+')
        body.bind('<<ThemeChanged>>',lambda _event:self._queue_fit(window),add='+')
        self._apply_fit(key)
        self._queue_fit(window)
        def settle():
            self._layout_delays.pop(key,None);self._queue_fit(window)
        self._layout_delays[key]=window.after(150,settle)

    def _forget_window_layout(self,window):
        key=str(window)
        for jobs in (self._layout_jobs,self._layout_delays):
            pending=jobs.pop(key,None)
            if pending:
                try:window.after_cancel(pending)
                except tk.TclError:pass
        self._layout_specs.pop(key,None)

    def _queue_fit(self,window=None):
        window=window or self.root
        key=str(window)
        if self.closed or key not in self._layout_specs or key in self._layout_busy or key in self._layout_jobs:return
        try:
            if not window.winfo_exists():return
            self._layout_jobs[key]=window.after_idle(lambda:self._apply_fit(key))
        except tk.TclError:pass

    def _apply_fit(self,key):
        self._layout_jobs.pop(key,None)
        specification=self._layout_specs.get(key)
        if not specification or key in self._layout_busy:return
        window,body,min_width,min_height,wraps=specification
        self._layout_busy.add(key)
        try:
            if not window.winfo_exists():
                self._layout_specs.pop(key,None);return
            window.update_idletasks()
            width=min_width if window is self.root else max(min_width,body.winfo_reqwidth())
            padding=32 if window is not self.root else self._dip(20)
            for label in wraps:label.configure(wraplength=max(180,width-padding))
            window.update_idletasks()
            width=min_width if window is self.root else max(min_width,body.winfo_reqwidth())
            if window is self.root and hasattr(self,'record_list') and self._records_expanded:
                limit=max(min_height,window.winfo_screenheight()-self._dip(90))
                current=self.record_list.viewport_height()
                chrome=max(0,body.winfo_reqheight()-current)
                available=max(self.ui_font.metrics('linespace')*3,limit-chrome)
                self.record_list.set_viewport_height(min(self.record_list.preferred_viewport_height,available))
                window.update_idletasks()
            height=max(min_height,body.winfo_reqheight())
            window.minsize(width,height)
            current=re.match(r'^(\d+)x(\d+)',window.geometry())
            if not current or (int(current[1]),int(current[2]))!=(width,height):window.geometry(f'{width}x{height}')
        except tk.TclError:
            self._layout_specs.pop(key,None)
        finally:self._layout_busy.discard(key)

    def _drag_start(self,event):
        self._drag_origin=(event.x_root-self.root.winfo_x(),event.y_root-self.root.winfo_y())

    def _drag_move(self,event):
        if self._drag_origin:
            self.root.geometry(f'+{max(0,event.x_root-self._drag_origin[0])}+{max(0,event.y_root-self._drag_origin[1])}')

    def log_path(self):
        return Path(self.workspace_value.strip()).expanduser().resolve()/'.logs'/'picker.log'

    @staticmethod
    def _safe_text(value,limit=1000):
        text=sanitize_text(value,max(limit,5000))
        text=re.sub(r'https?://[^\s<>"\']+',lambda m:safe_url(m.group()),text)
        text=re.sub(r'(?i)\b(token|session[_-]?id|cookie)\s*[:=]\s*[^\s,;，；]+',r'\1=[REDACTED]',text)
        return text[:limit]

    def _log(self,text):
        try:
            with self._log_lock:
                destination=self.log_path();destination.parent.mkdir(parents=True,exist_ok=True)
                with destination.open('a',encoding='utf-8') as stream:
                    stream.write(datetime.now().astimezone().isoformat(timespec='seconds')+' '+self._safe_text(text,3000).strip()+'\n')
        except OSError: pass

    def _send_state(self):
        value=getattr(self,'workspace_value','').strip()
        workspace=str(Path(value).expanduser().resolve()) if value else None
        current=getattr(self,'send_feedback',None)
        if current is None or (workspace!=getattr(self,'_feedback_workspace',None) and not current.active):
            self._feedback_workspace=workspace
            receipt=(Path(workspace)/'.handoffs'/'ui-receipts.json').resolve() if workspace else None
            if receipt is not None and not receipt.is_relative_to(Path(workspace)):
                receipt=None
            self.send_feedback=SendFeedback(receipt_path=receipt)
        return self.send_feedback

    def _page_revision(self):
        records=getattr(self,'_page_records',[])
        if not records:return None
        target=self._current_handoff_target()
        if not target or not isinstance(target.get('url'),str):return None
        try:
            page=self._selected_page()
            page_note=page_note_for_bundle(getattr(self,'_page_note',''))
            task_intent=learning_task_intent(page_note=page_note,
                annotations=(record['annotation'] for record in self._handoff_snapshot(records)))
        except ValueError:return None
        identity={'workspace':getattr(self,'workspace_value',''),'page':page,
                  'transport':'desktop-native-bridge','desktopDiscoveryPath':self._bridge_discovery(),
                  'taskIntent':task_intent,
                  'endpoint':self.endpoint.get() if hasattr(self,'endpoint') else None,
                  'targetId':self._current_handoff_target_id(),
                  'initialUrlSha256':hashlib.sha256(target['url'].encode('utf-8')).hexdigest(),
                  'modelSelection':getattr(self,'_model_selection',None),
                  'ordered':bool(self.sequence_ordered.get()),
                  'captures':[{'captureId':record['captureId'],'control':record.get('control'),
                               'annotation':record.get('annotation')} for record in records]}
        if page_note:identity['pageNote']=page_note
        return hashlib.sha256(json.dumps(identity,sort_keys=True,ensure_ascii=False).encode('utf-8')).hexdigest()

    def _capture_session_for_handoff(self):
        recorder=getattr(self,'_browser_recorder',None)
        if recorder is not None:
            live=recorder.snapshot()
            return portable_session(live,recorder.endpoint) if live is not None else None
        live = getattr(self, '_cross_tab_session', None)
        if live is not None:
            return portable_session(live.snapshot(), getattr(self,'_recording_endpoint',None))
        value = getattr(self, 'workspace_value', '').strip()
        if not value or not hasattr(self, 'endpoint'):
            return None
        root = Path(value).expanduser().resolve()
        if getattr(self, '_last_capture_session', None) is None:
            archive = (root / '.handoffs' / 'cross-tab-latest.json').resolve()
            if archive.is_relative_to(root) and archive.is_file():
                try:
                    saved = json.loads(archive.read_text(encoding='utf-8'))
                    self._last_capture_session = (root, saved.get('endpoint'), saved)
                except (OSError, ValueError, AttributeError):
                    pass
        cached = getattr(self, '_last_capture_session', None)
        return cached[2] if cached and cached[:2] == (root, self.endpoint.get().strip()) else None

    def _handoff_revision(self):
        session = self._capture_session_for_handoff()
        if session is None:
            return self._page_revision()
        events = session_events(session)
        if not events:
            return None
        cached = getattr(self,'records',{})
        annotations = [(event['captureId'], (cached.get(event['captureId']) or {}).get('annotation')) for event in events]
        scope = (getattr(self,'workspace_value',''), self.endpoint.get(),
                 getattr(self,'_model_selection',None), session['sessionId'], session['events'], annotations)
        return hashlib.sha256(json.dumps(scope,sort_keys=True,ensure_ascii=False).encode()).hexdigest()

    def _current_handoff_target(self):
        if getattr(self,'client',None) and self.client.connected and getattr(self,'current_target',None):
            return self.current_target
        index=self.page_combo.current()
        pages=getattr(self,'pages',[])
        target=pages[index] if 0<=index<len(pages) else None
        if getattr(self,'capture_mode','web')=='win' and (not target or not target.get('hwnd')):
            return getattr(self,'_win_recent_target',None)
        return target

    def _current_handoff_target_id(self):
        target=self._current_handoff_target()
        return target.get('id') if target else None

    def _page_list_label(self,index,page):
        url=page.get('url','')
        query=urlsplit(url).query
        params=sum(bool(field) for field in query.split('&'))
        state=f'{params} 参数 · ' if params else ''
        title=self._safe_text(page.get('title') or '未命名网页',32)
        host=urlsplit(safe_url(url)).hostname or '本地页面'
        return f'{index+1}. {state}{title} · {host}'

    @staticmethod
    def _handoff_snapshot(records):
        return [_bundle_capture(record,record['captureId'],page_identity(record.get('page'))) for record in records]

    def _render_send_feedback(self):
        if not hasattr(self,'send_panel'):return
        view=self._send_state().view()
        self.send_title.set(view['title'])
        self.send_title_label.configure(foreground='#087b6b' if view['phase'] in {'registered','duplicate','native-completed'} else '#b42318' if view['phase'] in {'failed','native-failed'} else '#9b6a00' if view['phase'] in {'unknown','index_failed'} else '#175bd7')
        message=view['message']
        if not view['active'] and view['phase'] in {'unknown','native-processing'} and SendFeedback._native_accepted(view['result']):
            message='已投递，结果待确认。点「在 ZCode 查看」。'
        if not view['active'] and view['phase']=='idle' and view.get('backgroundActiveCount',0)>0:
            message=f'另有 {view["backgroundActiveCount"]} 个页签正在 ZCode 学习中，切回可看进度。'
        if view['plan']:
            message=view['plan']+'。'+message
        self.send_detail.set(_two_line_summary(message,self.ui_font,self.palette_width-self._dip(24)))
        finished=view.get('completedAt') or ''
        self.send_time.set(f'{view["elapsed"]} 秒' if view['active'] else finished[11:19])
        if view['active']:
            self.send_progress.grid()
            if not self._send_progress_running:self.send_progress.start(70);self._send_progress_running=True
            if self._send_timer_job is None:self._send_timer_job=self.root.after(500,self._tick_send_feedback)
        else:
            if self._send_progress_running:self.send_progress.stop();self._send_progress_running=False
            self.send_progress.grid_remove()
            if self._send_timer_job is not None:
                self.root.after_cancel(self._send_timer_job);self._send_timer_job=None
        if view['result'] and (not view['active'] or view['result'].get('nativeAccepted') is True):self.receipt_button.grid()
        else:self.receipt_button.grid_remove()
        if SendFeedback._native_accepted(view['result']):
            self.view_zcode_button.grid();self.view_zcode_button.configure(state='disabled' if self._open_session_active else 'normal')
        else:self.view_zcode_button.grid_remove()
        self._queue_fit()

    def _tick_send_feedback(self):
        self._send_timer_job=None
        if not self.closed:
            self._render_send_feedback()
            self._sync_capture_orb()

    def open_send_receipt(self):
        view=self._send_state().view();result=view['result']
        lines=[view['title'],view['message']]
        if result.get('captureCount'):lines.append(f'控件数量：{result["captureCount"]}')
        if result.get('conversationTitle'):lines.append('对话：'+self._safe_text(result['conversationTitle'],120))
        if result.get('sessionId'):lines.append('ZCode 会话 ID：'+self._safe_text(result['sessionId'],200))
        if view['completedAt']:lines.append('记录时间：'+view['completedAt'])
        if view['summary']:lines.extend(['','ZCode 公开回复：',view['summary']])
        messagebox.showinfo('ZCode 发送回执','\n\n'.join(lines),parent=self.root)

    def view_zcode_session(self):
        if getattr(self,'_open_session_active',False) or self.closing:return
        result=self._send_state().view()['result']
        if not SendFeedback._native_accepted(result):
            self.status.set('当前没有已确认的 ZCode 原生会话可打开。');return
        session_id=result['sessionId'];workspace=self.workspace_value;discovery=self._bridge_discovery() or None
        request_id=uuid.uuid4().hex;self._open_session_request=request_id;self._open_session_active=True
        self.status.set('正在 ZCode 打开原对话；不会重新发送任务。');self._controls()
        def navigate():
            try:
                from control_forge.zcode.desktop_bridge import DesktopBridge
                opened=DesktopBridge(workspace,discovery_path=discovery).open_session(session_id)
                confirmed=isinstance(opened,dict) and opened.get('status')=='opened' and opened.get('sessionId',session_id)==session_id
                message='原对话已在 ZCode 打开，可切过去继续。' if confirmed else '原对话尚未确认打开；请检查桌面连接，不要重新发送任务。'
            except Exception as error:
                confirmed=False
                message='原对话未打开；'+(self._safe_text(error,170) if type(error).__name__=='DesktopBridgeError' else '桌面导航未确认（'+type(error).__name__+'）。')+' 不要重新发送任务。'
            self.events.put(('native-open-result',{'requestId':request_id,'opened':confirmed,'message':message}))
        self._background(navigate)

    def _controls(self):
        is_win=getattr(self,'capture_mode','web')=='win'
        win_active=bool(getattr(self,'_win_picker_window',None))
        connected=bool(self.client and self.client.connected) or bool(getattr(self,'_browser_recorder',None))
        saving=bool(self._pending_save_count())
        editing=bool(getattr(self,'editor_window',None))
        feedback=self._send_state().view()
        stopping=getattr(self,'_page_stop_pending',False)
        if is_win:
            capture_text='采集中 · Alt＋右键标注' if win_active else '开启桌面采集'
            self.connect_button.configure(state='disabled' if win_active or self.closing or saving else 'normal',text=capture_text)
            self.disconnect_button.configure(state='normal' if win_active and not self.closing and not saving else 'disabled')
            self.page_combo.configure(state='disabled' if win_active or editing or self.sending or self.exporting or saving else 'readonly')
            if hasattr(self,'launch_button'):self.launch_button.configure(state='disabled')
        else:
            capture_text='正在停止采集…' if stopping else '采集中 · Alt＋右键标注' if self.capture_enabled else '连接并开启采集'
            self.connect_button.configure(state='disabled' if self.connecting or self.closing or self.capture_enabled or saving or stopping else 'normal',text=capture_text)
            self.disconnect_button.configure(state='normal' if connected and not self.connecting and not self.closing and not saving else 'disabled')
            self.page_combo.configure(state='disabled' if connected or self.connecting or editing or self.sending or self.exporting or saving or stopping else 'readonly')
            if hasattr(self,'launch_button') and not getattr(self,'_browser_launch_active',False):
                self.launch_button.configure(state='normal')
        button_text=('提交采集会话' if self._capture_session_for_handoff() is not None else '交给 ZCode 学习') if feedback['buttonText']=='发给 ZCode' else feedback['buttonText']
        self.send_button.configure(state='disabled' if is_win or self.sending or self.exporting or self.closing or saving or editing or getattr(self,'_model_catalog_active',False) or getattr(self,'_desktop_connection_active',False) or getattr(self,'_bridge_install_active',False) or feedback['blocked'] else 'normal',text='正在保存标注…' if saving else button_text)
        self.export_button.configure(state='disabled' if is_win or self.exporting or self.sending or self.closing or saving or editing else 'normal')
        for widgets,disabled in ((getattr(self,'_settings_connection_controls',()),connected or self.connecting or self._browser_action_busy()),
                                 (getattr(self,'_settings_workspace_controls',()),connected or self.connecting or self.sending or self.exporting or saving or bool(getattr(self,'editor_window',None)) or getattr(self,'_model_catalog_active',False) or getattr(self,'_desktop_connection_active',False) or getattr(self,'_bridge_install_active',False)),
                                 (getattr(self,'_settings_zcode_controls',()),self.sending or getattr(self,'_backend_probe_active',False) or getattr(self,'_bridge_install_active',False)),
                                 (getattr(self,'_settings_desktop_controls',()),self.sending or getattr(self,'_desktop_connection_active',False) or getattr(self,'_model_catalog_active',False) or getattr(self,'_bridge_install_active',False))):
            for widget in widgets:
                try:
                    if widget.winfo_exists():widget.configure(state='disabled' if disabled else 'readonly' if isinstance(widget,ttk.Combobox) else 'normal')
                except tk.TclError:pass
        if hasattr(self,'record_list'):self._record_selection_changed()
        self._render_send_feedback()
        self._queue_fit()
        self._sync_capture_orb()

    def _has_blocking_send(self):
        runs=getattr(self,'_send_runs',None) or {}
        return any(not info.get('detached') for info in runs.values())

    def _unpack_run_event(self,value):
        if isinstance(value,tuple) and len(value)==2 and isinstance(value[0],str) and value[0] in (getattr(self,'_send_runs',None) or {}):
            run_id,payload=value
            return run_id,self._send_runs[run_id]['revision'],payload
        return None,None,value

    def _drain(self):
        if self.closed:return
        for _ in range(100):
            try:kind,value=self.events.get_nowait()
            except queue.Empty:break
            if kind=='error':
                self._log('未完成：'+value);self.status.set(self._safe_text(value,130).replace('\n',' '))
            elif kind in ('pages','pages-result'):
                if getattr(self,'capture_mode','web')!='web':continue
                active_id=None
                if kind=='pages-result':
                    if value.get('endpoint')!=self.endpoint.get().strip():continue
                    self._pages_endpoint=value['endpoint']
                    active_id=value.get('activeTargetId')
                    value=value['pages']
                previous=self._refresh_selected_id
                self.pages=value
                labels=[self._page_list_label(i,p) for i,p in enumerate(value)]
                self.page_combo.configure(values=labels)
                retained=next((i for i,p in enumerate(value) if previous and p.get('id')==previous),None)
                active=next((i for i,p in enumerate(value) if active_id and p.get('id')==active_id),None)
                connected_target=self.current_target if self.client and self.client.connected else None
                if active is not None and connected_target and connected_target.get('id')!=active_id:
                    if retained is not None:self.page_combo.current(retained)
                    if self.sending or self.exporting or self.editor_window or self.connecting or self._page_stop_pending:
                        self.status.set('请先完成本页操作，再刷新切换到浏览器中的当前页签。')
                    else:self.disconnect(select_after=active_id)
                    continue
                if active is not None:retained=active
                if retained is not None:self.page_combo.current(retained)
                elif len(value)==1:self.page_combo.current(0)
                else:self.page_choice.set('请选择目标网页' if value else '请先在 Chrome 中打开网站')
                if connected_target:
                    refreshed=next((p for p in value if p.get('id')==connected_target.get('id')),None)
                    if refreshed and refreshed.get('url')!=connected_target.get('url'):
                        self._on_main_page_navigation(refreshed['url'])
                self._update_saved_status()
                if active is not None:
                    self.status.set('已选中 Chrome 当前页签。')
                elif retained is not None or len(value)==1:
                    self.status.set('已选中页签。点「开始采集」。')
                else:
                    self.status.set('选择一个 Chrome 页签。' if value else '请在专用 Chrome 打开网页后刷新。')
                if getattr(self,'_browser_notice',None):
                    self.status.set(self._browser_notice);self._browser_notice=None
                self._log(f'刷新发现 {len(value)} 个普通网页；没有自动连接。')
            elif kind=='connected':
                self.current_target=value;self.current_identity=None;self.capture_enabled=False
                self._main_frame_id=value.get('_mainFrameId')
                self._remember_current_url(value.get('url'))
                self.capture_status.set('已连接，正在检查采集层');self.status.set('已连接所选网页，正在开启采集…')
                self.endpoint_entry.configure(state='disabled')
            elif kind=='cdp-checked':
                self._cdp_check_active=False
                endpoint,message=value
                if self.endpoint.get().strip()==endpoint:
                    self._browser_message(message)
            elif kind=='browser-launch-error':
                self._browser_message(value)
            elif kind=='browser-started':
                if value.get('endpoint'):self.endpoint.set(value['endpoint'])
                self._browser_notice=value.get('message') or ('已复用 Chrome；核对账号后刷新选页。' if value.get('status')=='reused' else 'Chrome 已启动；登录网站后刷新选页。')
                if value.get('status')=='reused':
                    self._browser_notice+=' 已复用当前端点；实际资料目录与登录账号尚未核对。'
                self.status.set(self._browser_notice)
                self._log('浏览器入口可用；网站登录由用户完成。')
                if getattr(self,'_orb',None):
                    self._browser_recording_needs_chrome=False
                    self._browser_message(self._browser_notice)
                else:self.refresh_pages()
            elif kind in ('browser-recording-started','browser-recording-failed','browser-recording-stopped'):
                if kind=='browser-recording-failed':
                    value,reason=value
                if value is not getattr(self,'_browser_recorder',None):continue
                self.connecting=False
                self.capture_enabled=kind=='browser-recording-started'
                if self.capture_enabled:
                    self.status.set('跨页采集中。左键自动匹配，Alt＋右键标注。')
                else:
                    self._browser_recorder=None
                    self._browser_recording_needs_chrome=kind=='browser-recording-failed'
                    self.status.set(f'采集启动失败（{reason}）。请到设置检测 CDP 连接。' if self._browser_recording_needs_chrome
                                    else '本次 Chrome 采集已结束。')
                self._send_state().select(self._handoff_revision())
            elif kind in ('browser-recording-warning','browser-recording-disconnected'):
                recorder,message=value
                if recorder is not getattr(self,'_browser_recorder',None):continue
                self._log(message)
                self.status.set(message)
                if kind=='browser-recording-disconnected':self._stop_browser_recording()
            elif kind=='browser-recording-event':
                if value is not getattr(self,'_browser_recorder',None):continue
                self._send_state().select(self._handoff_revision())
            elif kind=='browser-launch-finished':
                self._browser_launch_active=False;self.launch_button.configure(state='normal')
            elif kind=='pages-refresh-finished':
                if value==getattr(self,'_page_refresh_endpoint',None):self._page_refresh_active=False
            elif kind=='backend-probe-result':self._show_backend_probe_result(value)
            elif kind=='model-catalog-result':self._show_model_catalog(value)
            elif kind=='desktop-connection-result':self._show_desktop_connection(value)
            elif kind=='bridge-install-progress':
                if value.get('requestId')==getattr(self,'_bridge_install_request',None):self.desktop_status.set(self._safe_text(value.get('message') or '正在安装连接桥。',240))
            elif kind=='bridge-install-result':self._show_bridge_install(value)
            elif kind=='native-open-result':
                if value.get('requestId')==getattr(self,'_open_session_request',None):
                    self._open_session_active=False;self.status.set(self._safe_text(value.get('message') or '原对话打开结果未确认。',260))
            elif kind=='capture-mode':
                generation,enabled,url=value
                if generation!=self.connection_generation:continue
                self.capture_enabled=enabled
                if enabled:
                    self.current_identity=identity(url)
                    self._remember_current_url(url)
                self.capture_status.set('采集已开启' if enabled else '采集已关闭')
                if not getattr(self,'_page_stop_pending',False):
                    self.status.set('左键自动匹配 · Alt＋右键标注。' if enabled else '采集已关闭。')
                self._log(self.capture_status.get()+'；未切换浏览器标签页。')
            elif kind=='page-stop-finished':
                client,generation=value
                if generation==self.connection_generation and client is self.client:
                    self._page_stop_ready=(client,generation)
                    self._finish_page_stop_if_ready()
            elif kind=='saved':
                self.records[value['captureId']]=value
                name=self._safe_text(value.get('annotation',{}).get('name') or value['captureId'],26)
                self._update_saved_status(value['captureId']);self.status.set('已保存 · '+name);self._log('已保存控件：'+name)
            elif kind=='win-capture-target':
                self._win_recent_target=value
            elif kind=='win-save-result':
                token,finished,error=value
                self._finish_pending_save(token)
                finished(error)
            elif kind=='save-finished':
                self._finish_page_stop_if_ready()
                self._resume_cross_tab_follow()
            elif kind=='page-handoff-url':
                if len(value)==5:generation,endpoint,target_id,url,run_id=value
                else:generation,endpoint,target_id,url=value;run_id=None
                target=self._current_handoff_target()
                if (generation==self.connection_generation and endpoint==self.endpoint.get().strip()
                        and target and target.get('id')==target_id and target.get('url')!=url):
                    old_rev=self._send_runs[run_id]['revision'] if run_id and run_id in getattr(self,'_send_runs',{}) else None
                    if target is self.current_target:self._remember_current_url(url)
                    else:
                        target['url']=url
                        self._update_saved_status()
                    new_rev=self._page_revision()
                    self._send_state().use_verified_revision(new_rev,old_revision=old_rev)
                    if run_id and run_id in getattr(self,'_send_runs',{}) and new_rev is not None:
                        self._send_runs[run_id]['revision']=new_rev
            elif kind=='page-bundle':
                try:
                    self.root.clipboard_clear();self.root.clipboard_append(value['shortTask'])
                except tk.TclError as error:
                    self.status.set(f'已合并 {value["captureCount"]} 个控件，但复制失败。请重试复制或在记录目录打开任务。')
                    self._log('任务已导出，剪贴板复制失败：'+str(error))
                else:
                    if value.get('startMode')=='exact-url':
                        detail=f'起始地址完整保留，含 {value["startQueryCount"]} 个查询参数。'
                    elif value.get('startMode')=='live-tab-only':
                        detail='起始地址请从当前页签读取，交接时保留该页签。'
                    else:detail='请贴入 ZCode 对话。'
                    self.status.set(f'已合并 {value["captureCount"]} 个控件，交接说明已复制。'+detail)
                self._log(f'已导出本页任务：{value["bundleId"]}，{value["captureCount"]} 个已标注控件。')
            elif kind=='page-export-finished':
                run_id=value if isinstance(value,str) else None
                if run_id is not None and run_id in getattr(self,'_send_runs',{}):
                    run_info=self._send_runs.pop(run_id)
                    run_rev=run_info['revision']
                    if run_rev in getattr(self._send_state(),'_active_runs',{}):
                        self._send_state().fail('后台没有返回确认结果，请检查原对话；这份内容不会自动重发。',uncertain=True,revision=run_rev)
                elif run_id is None:
                    if self.sending and self._send_state().active:
                        self._send_state().fail('后台没有返回确认结果，请检查原对话；这份内容不会自动重发。',uncertain=True)
                self.sending=self._has_blocking_send()
                if not self.sending:self.exporting=False
            elif kind=='handoff-bundle':
                run_id,run_rev,bundle=self._unpack_run_event(value)
                self._send_state().progress('running',f'已合并 {bundle["captureCount"]} 个控件，正在等待 ZCode 处理。',revision=run_rev)
                self._log(f'已准备页面任务：{bundle["bundleId"]}，{bundle["captureCount"]} 个控件；等待 ZCode 桌面接纳与本轮处理。')
            elif kind=='handoff-progress':
                run_id,run_rev,event=self._unpack_run_event(value)
                if isinstance(event,dict):
                    message=event.get('message') or event.get('phase') or '正在交接到 ZCode…'
                    self._send_state().progress(event.get('phase') or event.get('type') or 'running',self._safe_text(message,200),details=event,revision=run_rev);self._log('ZCode：'+str(message))
                    if event.get('nativeAccepted') is True and event.get('sessionId'):
                        if run_id and run_id in getattr(self,'_send_runs',{}) and self._send_state().can_detach_native(revision=run_rev):
                            was_detached=self._send_runs[run_id].get('detached')
                            self._send_runs[run_id]['detached']=True
                            self.sending=self._has_blocking_send()
                            if not self.sending:self.exporting=False
                            if not was_detached:
                                self.status.set('已在 ZCode 处理中；现在可点「关闭」切换其他页签继续采集，切回本页仍可查看进度。')
                        elif run_rev is None or run_rev==self._send_state().current_revision:
                            self.status.set('已在 ZCode 打开，可切过去继续；本轮仍在处理。' if event.get('uiOpened') is True else '已在 ZCode 创建会话；尚未确认打开，正在处理。')
            elif kind=='handoff-result':
                run_id,run_rev,result=self._unpack_run_event(value)
                self._send_state().complete(result,revision=run_rev)
                if run_id and run_id in getattr(self,'_send_runs',{}):
                    self._send_runs.pop(run_id,None)
                self.sending=self._has_blocking_send()
                if not self.sending:self.exporting=False
                same_page=run_rev is None or run_rev==self._send_state().current_revision
                native_completed=isinstance(result,dict) and SendFeedback._native_completed(result)
                registered=isinstance(result,dict) and SendFeedback._registered(result)
                if native_completed:
                    if same_page:
                        self.status.set('ZCode 本轮已完成，可在已打开的原对话继续。' if result.get('uiOpened') is True else 'ZCode 本轮已完成；尚未确认打开，请到原对话查看。')
                    else:
                        self.status.set('后台另一页签的 ZCode 学习已完成，切回该页可查看回执。')
                    self._log('原生 ZCode 本轮完成；未用私有索引冒充桌面投递。会话：'+result['sessionId'])
                elif registered:
                    if same_page:
                        self.status.set('这份标注已发送过，没有重复提交。' if result.get('duplicate') else '已交给 ZCode，可在该对话继续补充。')
                    self._log('已完成 ZCode 任务并登记会话索引；打开同一项目继续聊。会话：'+result['sessionId'])
                else:
                    message=result.get('message') if isinstance(result,dict) else ''
                    prefix='ZCode 交接未完成。' if isinstance(result,dict) and result.get('status')=='failed' else 'ZCode 处理结果尚未确认。'
                    if same_page:
                        self.status.set(prefix+(' '+self._safe_text(message,150) if message else ' 请查看日志，不会自动重发。'))
                    self._log(prefix+' '+str(message or '没有收到桌面对话确认，不自动重发。'))
                if isinstance(result,dict):
                    if result.get('requestId'):self._log('ZCode 交接请求：'+str(result['requestId']))
                    if result.get('journalPath'):self._log('交接记录：'+str(result['journalPath']))
            elif kind=='handoff-error':
                run_id,run_rev,raw_err=self._unpack_run_event(value)
                error=raw_err if isinstance(raw_err,dict) else {'message':str(raw_err),'uncertain':True}
                self._send_state().fail(error.get('message') or '发送没有返回确认。',uncertain=error.get('uncertain') is True,revision=run_rev)
                if run_id and run_id in getattr(self,'_send_runs',{}):
                    self._send_runs.pop(run_id,None)
                self.sending=self._has_blocking_send()
                if not self.sending:self.exporting=False
                self._log('发送未完成：'+str(error.get('message','')))
            elif kind=='disconnected':
                generation,select_after=value if isinstance(value,tuple) else (value,None)
                if generation is None or generation==self.connection_generation:
                    selected=next((i for i,p in enumerate(self.pages) if select_after and p.get('id')==select_after),None)
                    if selected is not None:self.page_combo.current(selected)
                    self._reset_connection()
                    if selected is not None:self.status.set('已切换到浏览器中的当前页签，可重新开启采集。')
            elif kind=='cdp':
                generation,event=value
                if generation==self.connection_generation:self._handle_cdp(event)
                else:self._finish_pending_save(event.get('_pickerSaveToken'))
            elif kind=='cross-tab-target':
                session,event=value
                if session is self._cross_tab_session and (self.capture_enabled or self.connecting):
                    action=session.on_browser_event(event)
                    if action:self._handle_cross_tab_follow(action)
            elif kind=='cross-tab-attached':
                target=value['target']
                pages=value.get('pages') or []
                if pages:
                    self.pages=pages
                    self.page_combo.configure(values=[self._page_list_label(i,p) for i,p in enumerate(pages)])
                    idx=next((i for i,p in enumerate(pages) if p.get('id')==target.get('id')),None)
                    if idx is not None:self.page_combo.current(idx)
                self.current_target=target;self.current_identity=None;self.capture_enabled=False
                self._main_frame_id=target.get('_mainFrameId')
                self._remember_current_url(target.get('url'))
                self._update_saved_status()
                reason=value.get('reason')
                if reason=='popup-closed-return':
                    self.status.set('弹窗已关闭，已自动切回原页签继续采集。')
                else:
                    self.status.set('已自动跟随新弹出页签，跨页采集持续记录中。')
                self._log(f'跨页接续：{reason} -> {target.get("url","")}')
            elif kind=='cross-tab-follow-finished':
                self._cross_tab_following=False;self.connecting=False;self.refresh_button.configure(state='normal')
                closed_id,error=value
                session=self._cross_tab_session
                if closed_id and session:
                    fallback=session.on_target_destroyed(closed_id)
                    if fallback:self._pending_cross_tab_follow=fallback
                if not self._resume_cross_tab_follow() and error:
                    self._reset_connection()
                    self.status.set(self._safe_text(error,130))
                    self._log('跨页接续未完成：'+error)
            elif kind=='win-targets':
                if getattr(self,'capture_mode','web')!='win':continue
                previous=self._refresh_selected_id
                self.pages=[{'id':'all-windows'},*value]
                labels=['所有应用（悬停拾取）',*[f'[{p.get("processName") or "App"}] {self._safe_text(p.get("title") or "未命名窗口",28)}' for p in value]]
                self.page_combo.configure(values=labels)
                retained=next((i for i,p in enumerate(self.pages) if previous and p.get('id')==previous),0)
                self.page_combo.current(retained)
                self._update_saved_status()
                if not self._win_picker_window:
                    self.status.set('悬停拾取 · Alt＋右键标注。')
                self._log(f'Windows 模式刷新发现 {len(value)} 个可见窗口。')
            elif kind=='connect-finished':
                self.connecting=False;self.refresh_button.configure(state='normal')
                self._resume_cross_tab_follow()
            elif kind=='idle':self.busy=False
            elif kind=='exit-ready':
                self.closed=True;self.root.destroy();return
            self._controls()
        self.root.after(100,self._drain)

    def toggle_capture_mode(self):
        if self.connecting or self.sending or self.exporting or self.closing or self._pending_save_count() or getattr(self,'_page_stop_pending',False):
            self.status.set('当前有操作进行中，请完成后再切换模式。');return
        if getattr(self,'capture_mode','web')=='web':
            if os.name!='nt':
                self.status.set('桌面控件采集需要 Windows。');return
            if self.client and self.client.connected:
                self.status.set('请先点「关闭」停止当前网页采集，再切换到 Windows 模式。');return
            self.capture_mode='win'
            self._hover_highlight=getattr(self,'_mode_highlight',{}).get('win',True)
            self.heading_label.configure(text='⋮⋮  Win 控件采集')
            self.mode_button.configure(text='网页模式')
            self.pages=[{'id':'all-windows'}]
            self.page_combo.configure(values=('所有应用（悬停拾取）',))
            self.page_combo.current(0)
            self.status.set('点「开启桌面采集」，悬停在其他应用的控件上，按 Alt＋右键标注。')
            self._update_saved_status()
            self._controls()
            self.refresh_pages()
        else:
            if getattr(self,'_win_picker_window',None):
                self._win_picker_window.close()
                self._win_picker_window=None
            self.capture_mode='web'
            self._hover_highlight=getattr(self,'_mode_highlight',{}).get('web',False)
            self.heading_label.configure(text='⋮⋮  网页控件采集')
            self.mode_button.configure(text='Win模式')
            self.pages=[];self.page_combo.configure(values=());self.page_choice.set('先刷新，再选择目标网页')
            self.status.set('已切回网页（CDP）采集模式。')
            self._update_saved_status();self._controls()

    def _on_win_picker_closed(self):
        self._win_picker_window=None
        if getattr(self,'capture_mode','web')=='win':
            self.status.set('Win 采集已关闭。点「开始采集」可重新开启。')
        self._controls()

    def _save_win_card(self,card,finished):
        token=uuid.uuid4().hex
        with self._save_lock:
            self._pending_saves[token]=self.connection_generation
        self._controls()
        def save():
            error=''
            try:
                record=self._workspace().save_capture(card)
                self.events.put(('win-capture-target',record['page']))
                self.events.put(('saved',record))
            except Exception as exc:
                error=self._safe_text(exc,160) or '保存失败，请检查资料目录后重试。'
            finally:
                self.events.put(('win-save-result',(token,finished,error)))
        self._background(save)

    def refresh_pages(self):
        if getattr(self,'capture_mode','web')=='win':
            index=self.page_combo.current()
            self._refresh_selected_id=self.pages[index].get('id') if 0<=index<len(self.pages) else None
            self.status.set('正在扫描可见的 Windows 应用窗口…')
            def scan_win():
                from control_forge.desktop.win_bg_driver import Win32BackgroundDriver
                targets=Win32BackgroundDriver.list_windows(exclude_pids={os.getpid()})
                self.events.put(('win-targets',targets))
            self._background(scan_win)
            return
        if not self._reload_browser_settings():return
        if getattr(self,'_page_refresh_active',False):return
        index=self.page_combo.current()
        source=getattr(self,'_pages_endpoint',None)
        self._refresh_selected_id=self.pages[index].get('id') if source in (None,self.endpoint.get().strip()) and 0<=index<len(self.pages) else None
        if self.current_target and self.client and self.client.connected:self._refresh_selected_id=self.current_target.get('id')
        self.status.set('正在刷新网页列表…')
        self._refresh_pages_backend()

    def connect_and_capture(self):
        if getattr(self,'capture_mode','web')=='win':
            if getattr(self,'_win_picker_window',None):return
            index=self.page_combo.current()
            selected=self.pages[index] if 0<=index<len(self.pages) else {}
            target=selected if selected.get('hwnd') else None
            from control_forge.desktop.win_picker_ui import WinCaptureWindow
            try:
                self._win_picker_window=WinCaptureWindow(
                    self.root,target,
                    on_save=self._save_win_card,
                    on_close=self._on_win_picker_closed,
                    get_block_sensitive=self.block_sensitive_capture.get,
                    on_status=self.status.set,
                )
                self._win_picker_window.set_hover_highlight(self._hover_highlight)
            except (OSError,tk.TclError) as error:
                self.status.set('无法开启桌面采集。'+self._safe_text(error,130))
                return
            self.status.set('Win 采集中 · 悬停预览，Alt＋右键标注。' if self._hover_highlight
                            else 'Win 采集中 · 高亮关闭，Alt＋右键标注。')
            self._controls()
            return
        if self.connecting or self.capture_enabled or getattr(self,'_page_stop_pending',False):return
        if self.client and self.client.connected:
            expected=(self.client,self.connection_generation)
            endpoint,target=self.endpoint.get().strip(),self.current_target
            def resume():
                self._start_cross_tab_watcher(endpoint,target)
                self._set_mode(True,expected=expected)
            self.connect_button.configure(state='disabled');self._background(resume)
        else:self.connect_page()

    def reload_records(self):
        try:
            records=self._workspace().list_captures() if (Path(self.workspace_value)/'captures').is_dir() else []
            self.records={r['captureId']:r for r in records};self._update_saved_status()
        except Exception as error:
            self.records={}
            if hasattr(self,'record_list'):
                self._refresh_record_list(None)
                self.record_list.set_empty_text('当前目录无法读取')
            self.saved_status.set('当前资料目录的标注暂不可读取')
            self._log('读取记录失败：'+str(error));self.status.set(self._safe_text(error,130))

    def _update_saved_status(self,select_id=None):
        try:
            selected=self._selected_page()
        except ValueError:
            self.saved_status.set(f'当前目录共 {len(self.records)} 项 · 请先选页')
            if hasattr(self,'record_list'):self._refresh_record_list(None)
            return
        if hasattr(self,'record_list'):
            self._refresh_record_list(selected,select_id)
            count=len(self._page_records)
        else:
            count=0
            for record in self.records.values():
                try:
                    if page_identity(record.get('page'))==selected:count+=1
                except ValueError:continue
        if count:
            self.saved_status.set(f'本页已保存 {count} 项 · 仅含已落盘标注')
        else:
            pieces=[f'本页 0 个控件 · 当前目录共 {len(self.records)} 项']
            if getattr(self,'_page_note',''):pieces.append('页面说明已保存')
            self.saved_status.set(' · '.join(pieces))

    def _selected_page(self):
        target=self._current_handoff_target()
        return page_identity(target.get('url','') if target else '')

    def _remember_current_url(self,url):
        """Keep the selected tab's discovered URL aligned with its live main frame."""
        if not self.current_target or not isinstance(url,str) or not url:return
        self.current_target['url']=url
        target_id=self.current_target.get('id')
        for page in self.pages:
            if target_id and page.get('id')==target_id:
                page['url']=url
                break
        self._update_saved_status()

    def toggle_records(self):
        self._records_expanded=not self._records_expanded
        if self._records_expanded:self.records_panel.grid()
        else:self.records_panel.grid_remove()
        self.records_toggle.configure(text='收起' if self._records_expanded else '展开')
        self._queue_fit()

    def _refresh_record_list(self,page,select_id=None):
        selected=select_id or (self.record_list.selection() or [None])[0]
        records=[];ordered=False;note=''
        if page:
            try:
                workspace=self._workspace()
                records=workspace.list_page_captures(page)
                ordered=workspace.page_sequence(page)['ordered']
                note=workspace.page_note(page)
            except Exception as error:
                self._log('读取本页控件失败：'+str(error));self.status.set(self._safe_text(error,130))
        self._page_records=records
        self._page_note=note
        self.sequence_ordered.set(ordered)
        self.records_heading.set(f'本页控件 · {len(records)}'+(' · 有说明' if note else ''))
        if not records:
            if not page:empty_text='先选择网页'
            elif note:empty_text='说明已保存 · 右键标注控件'
            elif self.records:empty_text=f'当前目录共 {len(self.records)} 项，均在其他页'
            else:empty_text='到网页右键标注控件'
            self.record_list.set_empty_text(empty_text)
        self.record_list.set_records(records,selected_id=selected)
        self.record_list.set_ordered(ordered)
        self._send_state().select(self._handoff_revision())
        self._record_selection_changed()
        self._controls()

    def _selected_record(self):
        selected=(self.record_list.selection() or [None])[0]
        return next((record for record in self._page_records if record['captureId']==selected),None)

    def _record_selection_changed(self):
        blocked=self.exporting or self.sending or self.closing or self.connecting or bool(self._pending_save_count()) or bool(self.editor_window)
        self.record_list.set_busy(blocked)
        self.record_list.set_ordered(self.sequence_ordered.get())
        self.sequence_check.configure(state='disabled' if blocked or not self._page_records else 'normal')
        try:page_available=bool(self._selected_page())
        except ValueError:page_available=False
        if hasattr(self,'records_add_button'):
            self.records_add_button.configure(state='disabled' if blocked or not page_available else 'normal')
            self.records_remove_button.configure(state='disabled' if blocked or not page_available or not (self._page_records or getattr(self,'_page_note','')) else 'normal')
            for index in (0,1):self.records_add_menu.entryconfigure(index,state='disabled' if blocked or not page_available else 'normal')
            for index,enabled in ((0,bool(self._selected_record())),(1,bool(self._page_records)),(3,bool(getattr(self,'_page_note','')))):
                self.records_remove_menu.entryconfigure(index,state='normal' if enabled and page_available and not blocked else 'disabled')
        self._queue_fit()

    def _record_action_ready(self):
        if not self._can_edit_records():return False
        if self.connecting:
            self.status.set('正在连接网页，请完成后再修改本页资料。');return False
        try:self._selected_page()
        except ValueError:
            self.status.set('请先选中要管理的网页。');return False
        return True

    def _show_records_menu(self,button,menu):
        if not self._record_action_ready():return
        self._record_selection_changed()
        try:menu.tk_popup(button.winfo_rootx(),button.winfo_rooty()+button.winfo_height())
        finally:menu.grab_release()

    def show_records_add_menu(self):
        self._show_records_menu(self.records_add_button,self.records_add_menu)

    def show_records_remove_menu(self):
        self._show_records_menu(self.records_remove_button,self.records_remove_menu)

    def collect_page_controls(self):
        if not self._record_action_ready():return
        if self.capture_enabled:
            self.status.set('采集已开启，请到所选网页右键标注控件。');return
        self.connect_and_capture()

    def _record_page_unchanged(self,page,workspace):
        if self._selected_page()!=page or self._workspace().root!=workspace.root:
            raise RuntimeError('当前网页或资料目录已变化，请重新选择后再修改。')

    def _store_page_note(self,page,note,*,workspace=None,expected_note=None):
        if self.exporting or self.sending or self.closing or self.connecting or self._pending_save_count():
            raise RuntimeError('正在保存、连接或交接，请完成后再保存页面说明。')
        workspace=workspace or self._workspace()
        self._record_page_unchanged(page,workspace)
        saved=workspace.set_page_note(page,note,expected_note=expected_note)
        self._update_saved_status()
        if saved:
            self.status.set('页面说明已保存，下次发送会带上。' if self._page_records else '页面说明已保存。右键标注后才会增加控件数。')
        else:self.status.set('已移除页面说明，控件与旧交接快照保留。')
        return saved

    def edit_page_note(self):
        if not self._record_action_ready():return
        try:
            page=self._selected_page();workspace=self._workspace();initial=workspace.page_note(page)
        except Exception as error:self.status.set(self._safe_text(error,160));return
        w=tk.Toplevel(self.root);self.editor_window=w;w.title('页面说明');w.resizable(False,False);w.transient(self.root);w.attributes('-topmost',True)
        body=ttk.Frame(w,padding=12);body.pack(fill='both',expand=True);body.columnconfigure(0,weight=1)
        hint=ttk.Label(body,text='可补充用途和使用条件。要指定学到哪一步，可单列一行「验收范围：定位、动作、接口」。只查定位时写「验收范围：定位」。',foreground='#526780',wraplength=400,justify='left');hint.grid(row=0,column=0,sticky='ew',pady=(0,7))
        ttk.Label(body,text=self._safe_text(safe_url(page['url']),300),foreground='#526780',wraplength=400).grid(row=1,column=0,sticky='ew',pady=(0,7))
        field=tk.Text(body,height=8,width=44,wrap='word',font=self.ui_font,undo=True,relief='solid',borderwidth=1);field.insert('1.0',initial);field.grid(row=2,column=0,sticky='ew')
        error=tk.StringVar();error_label=ttk.Label(body,textvariable=error,foreground='#b42318',wraplength=400);error_label.grid(row=3,column=0,sticky='ew',pady=(5,0))
        footer=ttk.Frame(body);footer.grid(row=4,column=0,sticky='ew',pady=(7,0))
        def cancel():
            self.editor_window=None;w.destroy();self._controls()
        def save():
            note=field.get('1.0','end-1c').strip()
            if not note:
                error.set('页面说明不能为空；需要移除时请用“−”菜单。');self._queue_fit(w);return
            if len(note.encode('utf-8'))>MAX_PAGE_NOTE_BYTES:
                error.set(f'页面说明过长，请缩短到{MAX_PAGE_NOTE_BYTES}字节以内（约{MAX_PAGE_NOTE_BYTES//3}个汉字）。');self._queue_fit(w);return
            try:self._store_page_note(page,note,workspace=workspace,expected_note=initial)
            except Exception as failure:error.set(self._safe_text(failure,180));self._queue_fit(w);return
            cancel()
        ttk.Button(footer,text='取消',command=cancel).pack(side='right')
        ttk.Button(footer,text='保存说明',style='Primary.TButton',command=save).pack(side='right',padx=(0,6))
        w.protocol('WM_DELETE_WINDOW',cancel);w.grab_set();field.focus_set();self._controls();self._fit_window(w,body,430,310,wraps=(hint,error_label))

    def remove_page_note(self):
        if not self._record_action_ready():return
        try:
            page=self._selected_page();workspace=self._workspace();note=workspace.page_note(page)
            if not note:return
            if not messagebox.askyesno('移除页面说明','移除当前页面说明？\n本页控件、已发对话和旧交接包保持原样。',parent=self.root):return
            self._store_page_note(page,'',workspace=workspace,expected_note=note)
        except Exception as error:self.status.set(self._safe_text(error,160))

    def clear_page_controls(self):
        if not self._record_action_ready():return
        try:
            page=self._selected_page();workspace=self._workspace();ids=[record['captureId'] for record in self._page_records]
            if not ids:return
            if not messagebox.askyesno('清空本页控件',f'将本页的{len(ids)}个控件移入本地回收区？\n页面说明保留；其它页面、已发对话和旧交接包保持原样。',parent=self.root):return
            if not self._record_action_ready():return
            self._record_page_unchanged(page,workspace)
            result=workspace.clear_page_captures(page,expected_ids=ids)
            for capture_id in result['captureIds']:self.records.pop(capture_id,None)
            self._update_saved_status();self.status.set(f'已将本页{result["count"]}个控件移入回收区，页面说明保留。')
        except Exception as error:self.status.set(self._safe_text(error,160))

    def _select_record(self,capture_id):
        self._record_selection_changed()

    def _edit_record(self,capture_id):
        self.record_list.select(capture_id);self.edit_selected_record()

    def _delete_record(self,capture_id):
        self.record_list.select(capture_id);self.delete_selected_record()

    def _move_record(self,capture_id,direction):
        self.record_list.select(capture_id);self.move_selected_record(direction)

    def _can_edit_records(self):
        if self.exporting or self.sending or self.closing or self._pending_save_count():
            self.status.set('正在保存或交接，请完成后再修改控件。');return False
        if self.editor_window:
            self.editor_window.lift();return False
        return True

    def _store_record_annotation(self,capture_id,annotation):
        if self.exporting or self.sending or self.closing or self._pending_save_count():
            raise RuntimeError('正在保存或交接，请完成后再保存修改。')
        record=self._workspace().update_capture(capture_id,annotation)
        self.records[capture_id]=record
        self._update_saved_status(capture_id)
        self.status.set('已保存修改；下次发送将使用更新后的控件信息。')
        return record

    def edit_selected_record(self, capture_id=None):
        if not self._can_edit_records():return
        record=self.records.get(capture_id) if capture_id else self._selected_record()
        if not record:return
        capture_id=record['captureId'];annotation=record.get('annotation') or {}
        w=tk.Toplevel(self.root);self.editor_window=w;w.title('编辑控件');w.resizable(False,False);w.attributes('-topmost',True)
        if self.root.winfo_ismapped():w.transient(self.root)
        body=ttk.Frame(w,padding=12);body.pack(fill='both',expand=True);body.columnconfigure(0,weight=1)
        name=tk.StringVar(value=annotation.get('name',''))
        ttk.Label(body,text='名称').grid(row=0,column=0,sticky='w')
        name_entry=ttk.Entry(body,textvariable=name,width=44);name_entry.grid(row=1,column=0,sticky='ew',pady=(2,6))
        fields={}
        for row,key,label,height in ((2,'description','功能说明',3),(4,'preconditions','前置条件（例如：先填写编号，再点查询）',2),(6,'expectedResult','预期结果',2)):
            ttk.Label(body,text=label).grid(row=row,column=0,sticky='w')
            text=tk.Text(body,height=height,width=44,wrap='word',font=('Microsoft YaHei UI',9),undo=True,relief='solid',borderwidth=1)
            value=annotation.get(key,'');value='\n'.join(str(item) for item in value) if isinstance(value,list) else str(value)
            text.insert('1.0',value);text.grid(row=row+1,column=0,sticky='ew',pady=(2,6));fields[key]=text
        control=record.get('control') or {};locators=control.get('selectors') or control.get('locatorCandidates') or []
        location=safe_url(record.get('page',{}).get('url',''))
        evidence='\n'.join(str(item.get('value') or item.get('selector') or item.get('role') or '') for item in locators[:3] if isinstance(item,dict))
        ttk.Label(body,text='页面与定位证据（只读）',foreground='#526780').grid(row=9,column=0,sticky='w',pady=(8,2))
        readonly=tk.Text(body,height=3,width=44,wrap='word',font=('Microsoft YaHei UI',8),background='#edf1f7',relief='flat')
        readonly.insert('1.0',self._safe_text(location+'\n'+evidence,1400));readonly.configure(state='disabled');readonly.grid(row=10,column=0,sticky='ew')
        error=tk.StringVar();error_label=ttk.Label(body,textvariable=error,foreground='#b42318',wraplength=400);error_label.grid(row=11,column=0,sticky='ew',pady=(5,0))
        footer=ttk.Frame(body);footer.grid(row=12,column=0,sticky='ew',pady=(7,0))
        def cancel():
            self.editor_window=None;w.destroy();self._controls()
        def save():
            updated={key:text.get('1.0','end-1c').strip() for key,text in fields.items()}
            updated['name']=name.get().strip()
            if not updated['name'] or not updated['description']:
                error.set('名称和功能说明不能为空。');self._queue_fit(w);return
            if len(updated['name'])>120 or any(len(updated[key])>1500 for key in fields):
                error.set('名称最多 120 字，其他字段各最多 1500 字。');self._queue_fit(w);return
            try:self._store_record_annotation(capture_id,updated)
            except Exception as failure:error.set(self._safe_text(failure,180));self._queue_fit(w);return
            cancel()
        ttk.Button(footer,text='取消',command=cancel).pack(side='right')
        ttk.Button(footer,text='保存修改',style='Primary.TButton',command=save).pack(side='right',padx=(0,6))
        w.protocol('WM_DELETE_WINDOW',cancel);w.grab_set();name_entry.focus_set();self._controls();self._fit_window(w,body,430,480,wraps=(error_label,))

    def delete_selected_record(self):
        if not self._can_edit_records():return
        record=self._selected_record()
        if not record:return
        name=record.get('annotation',{}).get('name') or '这个控件'
        if not messagebox.askyesno('删除本页控件',f'将“{self._safe_text(name,100)}”移入本地回收区？\n以后不再发送这项；已经发出的对话和旧交接包保留原快照。',parent=self.root):return
        try:
            self._workspace().delete_capture(record['captureId']);self.records.pop(record['captureId'],None)
            self._update_saved_status();self.status.set('已移入本地回收区，下次发送不再包含这项。')
        except Exception as error:self.status.set(self._safe_text(error,160))

    def move_selected_record(self,direction):
        if direction not in (-1,1) or not self._can_edit_records():return
        record=self._selected_record()
        if not record:return
        ids=[item['captureId'] for item in self._page_records];index=ids.index(record['captureId']);destination=index+direction
        if not 0<=destination<len(ids):return
        ids[index],ids[destination]=ids[destination],ids[index]
        try:
            page=self._selected_page();self._workspace().set_page_sequence(page,ids,ordered=True)
            self._refresh_record_list(page,record['captureId']);self.status.set('已调整操作顺序，下次发送会带上步骤。')
        except Exception as error:self.status.set(self._safe_text(error,160))

    def save_sequence_declaration(self):
        if not self._can_edit_records():
            try:self._refresh_record_list(self._selected_page())
            except ValueError:pass
            return
        try:
            page=self._selected_page();ids=[item['captureId'] for item in self._page_records]
            self._workspace().set_page_sequence(page,ids,ordered=self.sequence_ordered.get())
            self._send_state().select(self._handoff_revision())
            self._record_selection_changed()
            self.status.set('已注明操作顺序；这表示你的流程说明，尚未执行验证。' if self.sequence_ordered.get() else '已取消操作顺序声明，列表仅供整理。')
            self._controls()
        except Exception as error:
            self.status.set(self._safe_text(error,160));self._refresh_record_list(self._selected_page())

    def export_page_task(self):
        self._begin_page_task(send=False)

    def send_page_to_zcode(self):
        self._begin_page_task(send=True)

    def _begin_page_task(self,send=False):
        if getattr(self,'capture_mode','web')=='win':
            self.status.set('Windows 控件标注可从「记录」查看。');return
        if self.exporting or self.sending:return
        if getattr(self,'_bridge_install_active',False):self.status.set('连接桥正在安装，请完成后再发送。');return
        model_selection=None
        if send:
            if getattr(self,'_model_provider_pending',None):
                self.status.set('请先选择服务商下的具体模型，或使用后端当前模型。');return
            try:model_selection=validate_model(getattr(self,'_model_selection',None))
            except SettingsError as error:self.status.set(str(error));return
            if model_selection is not None:
                if getattr(self,'_model_catalog_scope',None)!=self._model_scope():
                    self.refresh_model_catalog();self.status.set('正在核对当前后端模型目录；确认后请再次点击发送。');return
                if not any(row.get('available') and all(row.get(key)==value for key,value in model_selection.items()) for row in self._models):
                    self.status.set('上次选择的模型不在当前可用目录中，请在设置中重新选择。');return
        if getattr(self,'editor_window',None):
            self.status.set('请先保存或取消当前编辑，再发送。');self.editor_window.lift();return
        if self._pending_save_count():
            self.status.set(SAVE_WAIT_MESSAGE);self._controls();return
        event_recorder=getattr(self,'_browser_recorder',None)
        recording=self._capture_session_for_handoff() if send else None
        if event_recorder is not None and not recording:
            self.status.set('请先在 Chrome 中点击控件，再提交本次会话。');return
        if recording is not None and not session_events(recording):
            self.status.set('请先在本次会话标注控件或操作网页，再提交 ZCode。');return
        index=self.page_combo.current()
        client=self.client if self.client and self.client.connected else None
        target=self.current_target if client else self.pages[index] if 0<=index<len(self.pages) else None
        if not target and recording is None:
            self.status.set('请先选中要合并控件的页面。');return
        page_url=(target or {}).get('url','')
        cdp_endpoint=self.endpoint.get().strip()
        selected_target_id=(target or {}).get('id')
        runtime_command=cdp_runtime_command()
        try:
            expected_snapshot=self._handoff_snapshot(self._page_records) if send and recording is None else None
            expected_note=page_note_for_bundle(getattr(self,'_page_note','')) if send and recording is None else ''
        except (ValueError,TypeError,KeyError) as error:
            self.status.set('标注资料无效，请重新核对：'+self._safe_text(error,120));return
        run_revision=self._handoff_revision() if send else None
        if send and not self._send_state().begin(run_revision):
            self._render_send_feedback();self._controls();return
        run_id=uuid.uuid4().hex if send else None
        if send:
            if not hasattr(self,'_send_runs'):self._send_runs={}
            self._send_runs[run_id]={'revision':run_revision,'detached':False}
        expected_ordered=bool(self.sequence_ordered.get()) if send else False
        desktop_path=self.zcode_path.get().strip() or None
        bridge_discovery=self._bridge_discovery() or None
        generation=self.connection_generation
        self.exporting=True;self.sending=self._has_blocking_send() if send else self.sending;self._controls()
        self.status.set('正在整理本次采集会话…' if recording is not None else '正在合并本页已标注的控件…')
        def export():
            attempted=False
            try:
                workspace=self._workspace()
                if recording is not None:
                    live=getattr(self,'_cross_tab_session',None)
                    if event_recorder is not None:
                        recording_to_send=self._finish_browser_recording(event_recorder)
                        if not recording_to_send or recording_to_send['events']!=recording['events']:
                            raise RuntimeError('已保存刚发生的事件。请核对最新标注后再提交。')
                    elif live is not None:
                        if live.session_id != recording['sessionId'] or not client:
                            raise RuntimeError('采集会话正在切换，请稍后重试提交。')
                        self._set_mode(False, expected=(client,generation))
                        self._saved_page_barrier(client,generation)
                        if self._pending_save_count():
                            raise RuntimeError(SAVE_WAIT_MESSAGE)
                        recording_to_send=portable_session(live.snapshot(),cdp_endpoint)
                        if recording_to_send['events'] != recording['events']:
                            raise RuntimeError('会话刚有新操作或跳转，已暂停采集。请核对后再提交。')
                        self._stop_cross_tab_watcher()
                    else:
                        recording_to_send=recording
                    bundle=export_session_bundle(workspace,recording_to_send,cdp_endpoint)
                else:
                    current_url=(self._saved_page_barrier(client,generation) if client else
                                 self._discovered_handoff_url(cdp_endpoint,selected_target_id))
                    if page_identity(current_url)!=page_identity(page_url):
                        raise RuntimeError('原页签已切换到其他页面，请刷新选页并核对标注后再交接。')
                    if current_url!=page_url:
                        self.events.put(('page-handoff-url',(generation,cdp_endpoint,selected_target_id,current_url,run_id)))
                    if self._pending_save_count():raise RuntimeError(SAVE_WAIT_MESSAGE)
                    bundle=workspace.export_page_bundle(current_url,intent='learn-and-verify',
                        connection={'endpoint':cdp_endpoint,'targetId':selected_target_id},runtime_command=runtime_command)
                if send:
                    payload=json.loads(Path(bundle['bundlePath']).read_text(encoding='utf-8'))
                    if recording is None and ([item.get('capture') for item in payload.get('captures',[])]!=expected_snapshot
                            or bool((payload.get('sequence') or {}).get('ordered'))!=expected_ordered
                            or payload.get('pageNote','')!=expected_note):
                        raise RuntimeError('标注刚有变化，请先核对最新控件列表和页面说明，再点击发送。')
                    self.events.put(('handoff-bundle',(run_id,bundle)))
                    # Import lazily: startup/copy never starts the CLI or calls
                    # a model. The adapter confirms durable session indexing.
                    from control_forge.zcode.zcode_handoff import ZCodeHandoff, inspect_handoff
                    model_options={'modelSelection':model_selection} if model_selection is not None else {}
                    if bridge_discovery is not None:model_options['discovery_path']=bridge_discovery
                    inspection=inspect_handoff(workspace,bundle,**model_options)
                    previous=inspection.get('previous') or {}
                    mode_upgrade=previous.get('status')=='registered' and previous.get('mode')!='yolo'
                    if inspection.get('duplicate') and not inspection.get('canSubmit') and not inspection.get('canRegister') and not mode_upgrade:
                        result={**previous,'duplicate':True}
                    else:
                        adapter=ZCodeHandoff(workspace,commandPath=desktop_path,**model_options)
                        attempted=inspection.get('canSubmit') is True
                        result=adapter.send(bundle,on_event=lambda event:self.events.put(('handoff-progress',(run_id,event))))
                    self.events.put(('handoff-result',(run_id,result)))
                else:self.events.put(('page-bundle',bundle))
            except Exception as error:
                if send:self.events.put(('handoff-error',(run_id,{'message':sanitize_text(error,2000),'uncertain':attempted})))
                else:raise
            finally:self.events.put(('page-export-finished',run_id))
        self._background(export)

    @staticmethod
    def _open_external(path,text=False):
        if os.name=='nt':
            if text:subprocess.Popen(['notepad.exe',str(path)])
            else:os.startfile(str(path))
        else:subprocess.Popen(['open' if sys.platform=='darwin' else 'xdg-open',str(path)])

    def open_record_folder(self):
        try:
            root=Path(self.workspace_value).expanduser().resolve();folder=root/'captures' if (root/'captures').is_dir() else root
            folder.mkdir(parents=True,exist_ok=True);self._open_external(folder)
        except Exception as error:self.status.set(self._safe_text(error,130))

    def open_log(self):
        try:self._log('用户打开本地日志。');self._open_external(self.log_path(),text=True)
        except Exception as error:self.status.set(self._safe_text(error,130))

    def _settings_work_area(self):
        fallback=(0,0,self.root.winfo_screenwidth(),self.root.winfo_screenheight())
        if os.name!='nt':return fallback
        import ctypes
        from ctypes import wintypes
        class MonitorInfo(ctypes.Structure):
            _fields_=[('size',wintypes.DWORD),('monitor',wintypes.RECT),
                      ('work',wintypes.RECT),('flags',wintypes.DWORD)]
        user32=ctypes.windll.user32
        monitor_from_window=user32.MonitorFromWindow
        monitor_from_window.restype=wintypes.HMONITOR
        orbital=getattr(self,'_orb',None)
        anchor=orbital.window if orbital else self.root
        monitor=monitor_from_window(wintypes.HWND(anchor.winfo_id()),2)
        info=MonitorInfo(size=ctypes.sizeof(MonitorInfo))
        if not monitor or not user32.GetMonitorInfoW(wintypes.HMONITOR(monitor),ctypes.byref(info)):
            return fallback
        return info.work.left,info.work.top,info.work.right,info.work.bottom

    def _place_settings(self,window,work_area):
        left,top,right,bottom=work_area
        width,height=window.minsize()
        gap=self._dip(10)
        position=getattr(self,'_settings_position',None)
        if position is None:
            orb=getattr(self,'_orb',None)
            anchor=(orb.panel if orb.panel.state()=='normal' else orb.window) if orb else self.root
            x=anchor.winfo_x()+anchor.winfo_width()+gap
            y=anchor.winfo_y()
            if x+width+gap>right:x=anchor.winfo_x()-width-gap
        else:
            x,y=position
        x=max(left,min(x,right-width-gap))
        y=max(top,min(y,bottom-height-self._dip(34)))
        window.geometry(f'+{x}+{y}')

    def open_settings(self):
        if self.settings_window and self.settings_window.winfo_exists():self.settings_window.lift();return
        self._reload_browser_settings(prefer_disk=True)
        w=tk.Toplevel(self.root);w.withdraw();self.settings_window=w;w.title('连接与交接设置');w.resizable(False,False);w.attributes('-topmost',True)
        if self.root.winfo_ismapped():w.transient(self.root)
        work_area=self._settings_work_area()
        preferred_width=min(self._dip(570),work_area[2]-work_area[0]-self._dip(20))
        # Keep wrapped status text from feeding back into the requested notebook width.
        wrap_width=max(180,preferred_width-56)
        body=ttk.Frame(w,padding=12);body.pack(fill='both',expand=True);body.columnconfigure(0,weight=1)
        tabs=ttk.Notebook(body);tabs.grid(row=0,column=0,columnspan=3,sticky='nsew')
        paths=ttk.Frame(tabs,padding=10);paths.columnconfigure(1,weight=1)
        backend=ttk.Frame(tabs,padding=10);backend.columnconfigure(1,weight=1)
        native=ttk.Frame(tabs,padding=10);native.columnconfigure(1,weight=1)
        security=ttk.Frame(tabs,padding=10);security.columnconfigure(0,weight=1)
        tabs.add(paths,text='学习工作区');tabs.add(native,text='ZCode 桌面与模型');tabs.add(security,text='安全设定');tabs.add(backend,text='CLI 兼容诊断')
        ttk.Label(paths,text='学习/记录目录').grid(row=0,column=0,sticky='w',padx=(0,10))
        folder=ttk.Entry(paths,textvariable=self.workspace_path,width=42);folder.grid(row=0,column=1,sticky='ew')
        browse=ttk.Button(paths,text='选择',width=5,command=self.choose_workspace);browse.grid(row=0,column=2,padx=(7,0))
        recommend=ttk.Button(paths,text='使用推荐目录',command=self.choose_recommended_workspace);recommend.grid(row=1,column=1,sticky='w',pady=(7,0))
        workspace_hint=ttk.Label(paths,text='推荐固定使用“网页能力学习”资料目录，保存标注与能力文件。ZCode 桌面的学习项目可使用自己的工作区；连接后可显式统一目录，旧资料不会自动搬移。会话正文由 ZCode 管理。',foreground='#526780',wraplength=wrap_width,justify='left');workspace_hint.grid(row=2,column=0,columnspan=3,sticky='ew',pady=(8,10))
        ttk.Label(paths,text='CDP 地址').grid(row=3,column=0,sticky='w')
        ep=ttk.Entry(paths,textvariable=self.endpoint);ep.grid(row=3,column=1,columnspan=2,sticky='ew')
        ttk.Label(paths,text='Chrome 路径').grid(row=4,column=0,sticky='w',pady=(10,0))
        chrome=ttk.Entry(paths,textvariable=self.chrome_path);chrome.grid(row=4,column=1,sticky='ew',pady=(10,0))
        browse_chrome=ttk.Button(paths,text='选择',width=5,command=self.choose_chrome);browse_chrome.grid(row=4,column=2,padx=(7,0),pady=(10,0))
        ttk.Label(paths,text='Chrome 资料目录').grid(row=5,column=0,sticky='w',pady=(10,0))
        chrome_profile=ttk.Entry(paths,textvariable=self.chrome_profile_path);chrome_profile.grid(row=5,column=1,sticky='ew',pady=(10,0))
        browse_profile=ttk.Button(paths,text='选择',width=5,command=self.choose_chrome_profile);browse_profile.grid(row=5,column=2,padx=(7,0),pady=(10,0))
        profile_hint=ttk.Label(paths,text=f'Chrome 资料目录留空时使用 {recommended_chrome_profile()}。手动选择的目录会保留，切换学习目录不搬移浏览器资料。此项仅用于新启动的浏览器。Chrome 路径留空时自动查找，无浏览器可运行 Prepare-Chrome.cmd。',foreground='#526780',wraplength=wrap_width,justify='left');profile_hint.grid(row=6,column=0,columnspan=3,sticky='ew',pady=(10,0))
        actions=ttk.Frame(paths)
        actions.grid(row=7,column=0,columnspan=3,sticky='ew',pady=(10,0))
        self.cdp_check_button=ttk.Button(actions,text='检测 CDP 连接',command=self.check_browser)
        self.cdp_check_button.pack(side='left')
        self.chrome_open_button=ttk.Button(actions,text='打开或复用 Chrome',command=self.launch_browser)
        self.chrome_open_button.pack(side='left',padx=(8,0))
        hint='正在采集，停止采集后可修改连接。' if self.capture_enabled else '已有 CDP 网页可直接检测。保存后在悬浮球点「开始采集」。'
        self.browser_feedback=tk.StringVar(master=w,value=hint)
        ttk.Label(paths,textvariable=self.browser_feedback,wraplength=wrap_width,foreground='#28554b',
                  justify='left').grid(row=8,column=0,columnspan=3,sticky='ew',pady=(6,0))
        ttk.Label(backend,text='ZCode CLI').grid(row=0,column=0,sticky='w',padx=(0,10))
        zcode=ttk.Entry(backend,textvariable=self.zcode_path,width=42);zcode.grid(row=0,column=1,sticky='ew')
        browse_zcode=ttk.Button(backend,text='选择',width=5,command=self.choose_zcode);browse_zcode.grid(row=0,column=2,padx=(7,0))
        self.backend_probe_button=ttk.Button(backend,text='检测连接',command=self.probe_zcode_backend);self.backend_probe_button.grid(row=1,column=0,sticky='w',pady=(8,0))
        self._settings_backend_text=tk.Text(backend,height=4,width=60,wrap='word',font=(self.ui_font.actual('family'),8),state='disabled')
        self._settings_backend_text.grid(row=2,column=0,columnspan=3,sticky='ew',pady=(6,8));self._render_backend_diagnostics()
        cli_hint=ttk.Label(backend,text='独立 CLI 检测只检查版本与 app-server 通道，不证明桌面对话已接入。CLI 留空自动识别 PATH；也可选择 exe/cmd/bat/cjs/mjs/js。主发送通过 ZCode 桌面扩展，CLI 不是实时桌面接入的替代品。',foreground='#526780',wraplength=wrap_width,justify='left');cli_hint.grid(row=3,column=0,columnspan=3,sticky='ew',pady=(8,0))
        ttk.Label(native,text='连接文件（可选）').grid(row=0,column=0,sticky='w',padx=(0,8))
        discovery=ttk.Entry(native,textvariable=self.desktop_bridge_path,width=36);discovery.grid(row=0,column=1,sticky='ew')
        browse_bridge=ttk.Button(native,text='选择',width=5,command=self.choose_desktop_bridge);browse_bridge.grid(row=0,column=2,padx=(7,0))
        self.install_bridge_button=ttk.Button(native,text='安装连接桥',command=self.install_desktop_connector);self.install_bridge_button.grid(row=1,column=0,sticky='w',pady=(9,0))
        self.desktop_connect_button=ttk.Button(native,text='连接并授权',command=self.connect_zcode_desktop);self.desktop_connect_button.grid(row=1,column=1,sticky='w',pady=(9,0))
        self.models_refresh_button=ttk.Button(native,text='刷新模型',command=self.refresh_model_catalog);self.models_refresh_button.grid(row=1,column=2,sticky='e',pady=(9,0))
        desktop_hint=ttk.Label(native,textvariable=self.desktop_status,foreground='#526780',wraplength=wrap_width,justify='left');desktop_hint.grid(row=2,column=0,columnspan=3,sticky='ew',pady=(7,0))
        self._desktop_hint_label=desktop_hint
        ttk.Label(native,text='服务商').grid(row=3,column=0,sticky='w',pady=(8,0))
        self.model_provider_combo=ttk.Combobox(native,textvariable=self.model_provider_choice,state='readonly',width=1)
        self.model_provider_combo.grid(row=3,column=1,columnspan=2,sticky='ew');self.model_provider_combo.bind('<<ComboboxSelected>>',lambda _:self._choose_model_provider())
        ttk.Label(native,text='本会话模型').grid(row=4,column=0,sticky='w',pady=(8,0))
        self.model_combo=ttk.Combobox(native,textvariable=self.model_choice,state='readonly',width=1)
        self.model_combo.grid(row=4,column=1,columnspan=2,sticky='ew',pady=(8,0));self.model_combo.bind('<<ComboboxSelected>>',lambda _:self._choose_session_model())
        catalog_hint=ttk.Label(native,textvariable=self.model_catalog_status,foreground='#526780',wraplength=wrap_width,justify='left');catalog_hint.grid(row=5,column=0,columnspan=3,sticky='ew',pady=(7,0))
        self.desktop_workspace_button=ttk.Button(native,text='使用 ZCode 学习空间',command=self.use_desktop_learning_workspace);self.desktop_workspace_button.grid(row=6,column=0,columnspan=3,sticky='w',pady=(7,0))
        hint=ttk.Label(native,text='首次：安装连接桥 → 在 ZCode 按 Ctrl+K 打开命令中心执行“重新加载扩展”一次 → 连接并授权，无需退出 App。多实例需明确选择连接文件。模型只对本会话生效；发送请求完全访问，权限以 ZCode 原生授权及会话状态为准。安装完成不代表桌面已连接或已授权。',foreground='#5a6b83',wraplength=wrap_width,justify='left');hint.grid(row=7,column=0,columnspan=3,sticky='ew',pady=(9,4))
        ttk.Checkbutton(security,text='禁止采集与监控密码 / 凭据输入框（开启后拦截；取消则放行本地 JEV 录入）',variable=self.block_sensitive_capture).grid(row=0,column=0,sticky='w',pady=(2,8))
        security_hint=ttk.Label(security,text='说明：JEV 交互识别引擎完全运行在本机页面内。\n• 勾选此项时：所有密码框（type="password"）、验证码与凭据输入框均不可被 JEV 监控或右键标注；\n• 取消勾选时：允许放行，JEV 会自动将其识别为「密码/凭据输入框」并支持本地录入与右键说明。',foreground='#526780',wraplength=wrap_width,justify='left');security_hint.grid(row=1,column=0,sticky='ew',pady=(0,8))
        self._populate_model_choices()
        self._sync_desktop_workspace_button()
        def done():
            if not self._persist_settings(create_workspace=True,allow_repair=True,apply_workspace=True):return
            self._log('已保存本机路径与会话模型选择。');w.destroy()
        self.settings_done_button=ttk.Button(body,text='保存并完成',command=done);self.settings_done_button.grid(row=1,column=2,sticky='e',pady=(10,0))
        secondary=ttk.Frame(body);secondary.grid(row=1,column=0,columnspan=2,sticky='w',pady=(10,0))
        ttk.Button(secondary,text='打开记录目录',style='Quiet.TButton',command=self.open_record_folder).pack(side='left')
        ttk.Button(secondary,text='查看日志',style='Quiet.TButton',command=self.open_log).pack(side='left',padx=(8,0))
        self._settings_connection_controls=(ep,chrome,browse_chrome,chrome_profile,browse_profile,self.cdp_check_button,self.chrome_open_button)
        self._settings_workspace_controls=(folder,browse,recommend)
        self._settings_zcode_controls=(zcode,browse_zcode,self.backend_probe_button)
        self._settings_desktop_controls=(discovery,browse_bridge,self.install_bridge_button,self.desktop_connect_button,self.models_refresh_button,self.model_provider_combo,self.model_combo,self.desktop_workspace_button)
        w.protocol('WM_DELETE_WINDOW',done)
        self._controls()
        self._fit_window(w,body,preferred_width,340)
        self._place_settings(w,work_area)
        def remember_position(event):
            if event.widget is w and w.winfo_ismapped():self._settings_position=(w.winfo_x(),w.winfo_y())
        w.bind('<Configure>',remember_position,add='+')
        if getattr(self,'_orb',None) or self.root.winfo_ismapped():w.deiconify()

    def _workspace_selection_busy(self):
        return (self.sending or self.exporting or self.closing or self.connecting
                or getattr(self,'editor_window',None) or getattr(self,'_page_stop_pending',False)
                or bool(self._pending_save_count()) or bool(getattr(self,'_browser_recorder',None))
                or bool(self.client and self.client.connected))

    def _persist_settings(self,create_workspace=False,allow_repair=False,*,apply_workspace=False):
        if not hasattr(self,'_settings_store'):return True
        try:
            if getattr(self,'_settings_load_failed',False) and not allow_repair:
                raise SettingsError('原配置读取失败，请在设置中“保存并完成”确认重建；原文件未改动。')
            if getattr(self,'_model_provider_pending',None):raise SettingsError('请为所选服务商选择模型，或选择跟随后端。')
            browser_original=getattr(self,'_browser_settings_original',None)
            browser_pending=getattr(self,'_browser_settings_pending',None)
            browser=self._browser_form_values()
            if browser_pending is not None and browser==browser_original:
                browser=browser_pending;browser_original=browser_pending
            workspace_draft=self.workspace_path.get() if apply_workspace else self.workspace_value
            block_sensitive_var=getattr(self,'block_sensitive_capture',None)
            value=clean_settings({'schemaVersion':1,'workspaceDir':workspace_draft,
                'zcodeCli':self.zcode_path.get(),'chromeExe':self.chrome_path.get(),
                'chromeProfileDir':self.chrome_profile_path.get(),
                'cdpEndpoint':self.endpoint.get(),
                'desktopBridgeFile':self._bridge_discovery(),
                'modelSelection':getattr(self,'_model_selection',None),
                **({'blockSensitiveCapture':bool(block_sensitive_var.get())} if block_sensitive_var is not None else {}),**browser})
            if not value['workspaceDir']:raise SettingsError('请选择固定的学习工作区。')
            selected_workspace=PickerSettings.choose_workspace(saved=value['workspaceDir'])
            previous_workspace=Path(self.workspace_value).resolve()
            workspace_changed=selected_workspace!=previous_workspace
            if workspace_changed and self._workspace_selection_busy():
                raise SettingsError('请先停止采集并等待保存或交接完成，再切换学习目录。')
            value['workspaceDir']=str(selected_workspace)
            if create_workspace:selected_workspace.mkdir(parents=True,exist_ok=True)
            options={}
            baseline=getattr(self,'_browser_settings_baseline',None)
            if baseline is not None and not (allow_repair and getattr(self,'_settings_load_failed',False)):
                options={'browser_baseline':baseline,'browser_original':browser_original}
            saved=self._settings_store.save(value,**options)
            self._browser_settings_baseline=PickerSettings.browser_values(saved)
            override=getattr(self,'_endpoint_override',None)
            if override is not None and value.get('cdpEndpoint')!=clean_settings({'schemaVersion':1,'cdpEndpoint':override})['cdpEndpoint']:
                self._endpoint_override=None
            if self._browser_settings_idle(allow_dialog=True):self._apply_browser_settings(saved)
            else:
                self._browser_settings_pending=PickerSettings.browser_values(saved)
                self._browser_settings_original=self._browser_form_values()
            self._settings_warning=''
            self._settings_load_failed=False
            if apply_workspace:
                self.workspace_value=str(selected_workspace)
                self.workspace_path.set(self.workspace_value)
                self.reload_records()
                if workspace_changed:
                    self._log(f'学习目录已切换；原资料仍在 {previous_workspace}')
                    self.status.set('学习目录已切换。原标注和页面说明保留在原目录。')
            self._sync_live_security_policy()
            return True
        except (SettingsError,OSError) as error:
            self.status.set('本机设置未保存：'+self._safe_text(error,150))
            return False

    def choose_recommended_workspace(self):
        if self._workspace_selection_busy():return
        self.workspace_path.set(str(recommended_workspace().resolve()))
        self._persist_settings(create_workspace=True,apply_workspace=True)

    def _browser_form_values(self):
        return {'chromeExe':self.chrome_path.get(),'chromeProfileDir':self.chrome_profile_path.get(),
                'cdpEndpoint':self.endpoint.get()}

    def _browser_settings_idle(self,allow_dialog=False):
        if getattr(self,'_browser_recorder',None):return False
        if getattr(self,'client',None) and self.client.connected:return False
        if any(getattr(self,name,False) for name in ('connecting','sending','exporting','closing','busy',
                'editor_window','_browser_launch_active','_cdp_check_active','_page_refresh_active','_backend_probe_active',
                '_model_catalog_active','_desktop_connection_active','_bridge_install_active','_open_session_active')):return False
        if self._pending_save_count():return False
        window=getattr(self,'settings_window',None)
        if window and not allow_dialog:
            try:
                if window.winfo_exists():return False
            except tk.TclError:pass
        return True

    def _apply_browser_settings(self,saved):
        previous=(getattr(self,'_browser_settings_original',None) or {}).get('cdpEndpoint',self.endpoint.get()).strip()
        self.chrome_path.set(saved.get('chromeExe',''))
        self.chrome_profile_path.set(saved.get('chromeProfileDir',''))
        self.endpoint.set(getattr(self,'_endpoint_override',None) or saved.get('cdpEndpoint') or DEFAULT_CDP_ENDPOINT)
        self._browser_settings_baseline=PickerSettings.browser_values(saved)
        self._browser_settings_original=self._browser_form_values()
        self._browser_settings_pending=None
        if previous!=self.endpoint.get().strip():
            self.pages=[];self._pages_endpoint=None;self._refresh_selected_id=None;self.current_target=None;self.current_identity=None
            self.page_combo.configure(values=())
            self.page_choice.set('CDP 地址已更新，请刷新后选页')
            self._update_saved_status()

    def _reload_browser_settings(self,prefer_disk=False):
        store=getattr(self,'_settings_store',None)
        if store is None or not self._browser_settings_idle():return True
        original=getattr(self,'_browser_settings_original',None)
        if not prefer_disk and original is not None and self._browser_form_values()!=original:return True
        try:
            if not store.path.exists():return True
            saved=store.load()
        except (SettingsError,OSError) as error:
            self._settings_load_failed=True
            self.status.set('本机浏览器设置读取失败：'+self._safe_text(error,150));return False
        self._settings_load_failed=False
        if PickerSettings.browser_values(saved)!=getattr(self,'_browser_settings_baseline',None) or getattr(self,'_browser_settings_pending',None) is not None:
            self._apply_browser_settings(saved)
        return True

    def _model_scope(self):
        return ('desktop-native-bridge',self._bridge_discovery(),self.workspace_value.strip())

    def _bridge_discovery(self):
        variable=getattr(self,'desktop_bridge_path',None)
        return variable.get().strip() if variable else ''

    def choose_desktop_bridge(self):
        selected=filedialog.askopenfilename(title='选择明确的 ZCode 桌面连接文件',filetypes=[('桌面连接文件','*.json')],parent=self.settings_window or self.root)
        if selected:self.desktop_bridge_path.set(selected)

    def _set_desktop_status(self,text,tone='neutral'):
        self.desktop_status.set(text)
        colors={'ok':'#166534','error':'#b42318','neutral':'#526780'}
        label=getattr(self,'_desktop_hint_label',None)
        try:
            if label and label.winfo_exists():label.configure(foreground=colors.get(tone,'#526780'))
        except tk.TclError:pass
        if getattr(self,'settings_window',None):self._queue_fit(self.settings_window)

    def _sync_desktop_workspace_button(self):
        button=getattr(self,'desktop_workspace_button',None)
        if not button:return
        directory=(getattr(self,'_desktop_health',None) or {}).get('workspacePath')
        aligned=False
        if isinstance(directory,str) and Path(directory).is_absolute():
            try:aligned=Path(self.workspace_path.get().strip()).expanduser().resolve()==Path(directory).resolve()
            except (OSError,ValueError):aligned=False
        try:
            if button.winfo_exists():button.configure(text='✓ 已使用 ZCode 学习空间' if aligned else '使用 ZCode 学习空间')
        except tk.TclError:pass

    @staticmethod
    def _desktop_auth_guidance(error):
        code=getattr(error,'code',None)
        raw=str(error or '').strip()
        lower=raw.lower()
        if code=='not_connected' or '未发现zcode桌面连接' in lower or '当前不可用' in lower:
            return ('未检测到 ZCode 连接桥，无法发起授权。\n'
                    '1) 切到 ZCode 桌面，按 Ctrl+K 打开命令中心，执行“重新加载扩展”；\n'
                    '2) 确认插件「网页能力学习（cdp-picker-bridge）」已启用；\n'
                    '3) 回到此处再点“连接并授权”。')
        if code=='ambiguous_instances':
            return '检测到多个活动 ZCode 窗口实例，请在上方「连接文件（可选）」明确选择一个连接文件后再点“连接并授权”。'
        if any(k in lower for k in ('timeout','timed out','超时')):
            return ('等待 ZCode 授权超时。\n'
                    '请切到 ZCode 窗口检查是否有待确认的权限弹窗并点“批准”；若弹窗已消失，请回到此处再次点“连接并授权”。')
        if (code in {'not-granted','denied','rejected','unauthorized','permission_denied'}
                or any(k in lower for k in ('fullaccess','拒绝','取消','未批准','未确认','授权'))):
            return ('ZCode 尚未批准会话授权。\n'
                    '1) 请切回 ZCode 桌面，查看「网页能力学习」弹出的权限请求，批准「会话写入 / 完全访问（sessions.fullAccess）」；\n'
                    '2) 若没有弹窗或之前误点了拒绝，回到此处重新点“连接并授权”即可再次触发授权窗。')
        return f'ZCode 连接或授权失败：{raw}\n请切到 ZCode 按 Ctrl+K 执行“重新加载扩展”并确认权限弹窗后重试。'

    def connect_zcode_desktop(self):
        if getattr(self,'_desktop_connection_active',False) or getattr(self,'_bridge_install_active',False) or self.sending or self.exporting or self.closing:return
        if not self._persist_settings(create_workspace=True):return
        scope=self._model_scope();request_id=uuid.uuid4().hex
        self._desktop_connection_active=True;self._desktop_connection_request=request_id
        self._set_desktop_status('正在连接 ZCode 桌面… 请留意 ZCode 窗口弹出的权限请求并点击“批准”。','neutral')
        self._controls()
        def connect():
            try:
                from control_forge.zcode.desktop_bridge import DesktopBridge
                bridge=DesktopBridge(scope[2],discovery_path=scope[1] or None)
                grant=bridge.authorize_connection()
                granted=grant.get('granted') if isinstance(grant,dict) else None
                if not isinstance(granted,list) or any(not isinstance(item,str) for item in granted) or 'sessions.fullAccess' not in granted:
                    raise SettingsError('ZCode 未确认 sessions.fullAccess 原生会话授权。')
                health=bridge.health()
                if not isinstance(health,dict) or health.get('nativeSessions') is not True or health.get('transport')!='zcode-extension-host':
                    raise SettingsError('当前 ZCode 桌面未确认提供原生会话接口，请确认 ZCode 版本支持扩展会话。')
                if health.get('authorized') is not True:
                    raise SettingsError('原生授权回读未确认。')
                result={'ok':True,'health':{key:health[key] for key in ('workspacePath','applicationVersion','version') if key in health}}
            except Exception as error:
                if isinstance(error,SettingsError) or type(error).__name__=='DesktopBridgeError':
                    message=self._safe_text(self._desktop_auth_guidance(error),420)
                else:
                    message=self._safe_text(self._desktop_auth_guidance(RuntimeError(type(error).__name__)),420)
                result={'ok':False,'message':message}
            self.events.put(('desktop-connection-result',{'requestId':request_id,'scope':scope,'result':result}))
        self._background(connect)

    def install_desktop_connector(self):
        if getattr(self,'_bridge_install_active',False) or getattr(self,'_desktop_connection_active',False) or getattr(self,'_model_catalog_active',False) or self.sending or self.exporting or self.closing:return
        if not self._persist_settings(create_workspace=True):return
        command=self.zcode_path.get().strip() or None;workspace=self.workspace_value
        request_id=uuid.uuid4().hex;self._bridge_install_request=request_id;self._bridge_install_active=True
        self.desktop_status.set('正在通过所选 CLI 安装随包连接桥；不调用模型、不代为授权、不重启 ZCode。')
        self._controls()
        def install():
            try:
                from control_forge.zcode.bridge_setup import install_connector
                result=install_connector(commandPath=command,cwd=workspace,on_event=lambda event:
                    self.events.put(('bridge-install-progress',{'requestId':request_id,'message':event.get('message') or event.get('phase')})))
            except Exception as error:
                result={'installed':False,'message':self._safe_text(error,300) if isinstance(error,ValueError) else '安装未完成（'+type(error).__name__+'）；没有重启 ZCode 或发送模型任务。'}
            self.events.put(('bridge-install-result',{'requestId':request_id,'commandInput':command,'result':result}))
        self._background(install)

    def _show_bridge_install(self,value):
        if not isinstance(value,dict) or value.get('requestId')!=getattr(self,'_bridge_install_request',None):return
        self._bridge_install_active=False
        result=value.get('result') if isinstance(value.get('result'),dict) else {}
        self._desktop_health={};self._model_catalog_scope=None;self._models=[]
        self._populate_model_choices()
        self._sync_desktop_workspace_button()
        self.desktop_status.set(self._safe_text(result.get('message') or '连接桥安装结果未确认。',380)+
            '\n安装时 CLI：'+self._safe_text(value.get('commandInput') or '自动识别（PATH）',180))
        self.status.set('连接桥已安装；请在 ZCode 按 Ctrl+K 打开命令中心执行“重新加载扩展”一次，再连接并授权。' if result.get('installed') is True else '连接桥安装未完成，请查看设置中的阶段与退出码。')

    def _show_desktop_connection(self,value):
        if not isinstance(value,dict) or value.get('requestId')!=getattr(self,'_desktop_connection_request',None):return
        self._desktop_connection_active=False;self._desktop_health={}
        result=value.get('result') if isinstance(value.get('result'),dict) else {}
        if tuple(value.get('scope',()))!=self._model_scope():
            self._set_desktop_status('连接设置已改变，请重新连接当前 ZCode 桌面。','neutral');self._sync_desktop_workspace_button();return
        if result.get('ok') is True:
            self._desktop_health=result.get('health') or {}
            directory=self._desktop_health.get('workspacePath')
            self._set_desktop_status(
                '✓ 已连接 ZCode 桌面，原生会话授权已确认。下一步可点「刷新模型」选择模型。'
                +('\nZCode 学习空间：'+self._safe_text(directory,300) if directory else ''),
                'ok')
        else:
            self._set_desktop_status(self._safe_text(result.get('message') or '尚未连接 ZCode 桌面。',420),'error')
        self._sync_desktop_workspace_button()

    def use_desktop_learning_workspace(self):
        if self._workspace_selection_busy():
            self._set_desktop_status('当前正在采集或发送中，请停止采集/等待完成后再切换学习空间。','error');return
        directory=(getattr(self,'_desktop_health',None) or {}).get('workspacePath')
        if not isinstance(directory,str) or not Path(directory).is_absolute() or not Path(directory).is_dir():
            self._set_desktop_status('尚未获取到 ZCode 学习空间，请先点上方「连接并授权」。','error');return
        resolved=str(Path(directory).resolve())
        already=False
        try:already=Path(self.workspace_path.get().strip()).expanduser().resolve()==Path(resolved)
        except (OSError,ValueError):already=False
        if already:
            self._sync_desktop_workspace_button()
            self._set_desktop_status('✓ 当前已在使用 ZCode 学习空间：\n'+self._safe_text(resolved,300),'ok')
            self.status.set('当前已在使用 ZCode 学习空间。')
            return
        self.workspace_path.set(resolved)
        if self._persist_settings(apply_workspace=True):
            self._sync_desktop_workspace_button()
            self._set_desktop_status('✓ 已将学习/记录目录切换为 ZCode 学习空间：\n'+self._safe_text(resolved,300)+'\n（旧目录原有标注保留，不会自动搬移）','ok')
            self.status.set('已使用 ZCode 学习空间；原标注保留在原目录。')

    def _render_backend_diagnostics(self):
        widget=getattr(self,'_settings_backend_text',None)
        try:
            if widget and widget.winfo_exists():
                widget.configure(state='normal');widget.delete('1.0','end')
                widget.insert('1.0',self.backend_probe_status.get());widget.configure(state='disabled')
        except tk.TclError:pass

    def refresh_model_catalog(self):
        if getattr(self,'_model_catalog_active',False) or getattr(self,'_bridge_install_active',False) or self.sending or self.exporting or self.closing:return
        if not self._persist_settings(create_workspace=True):return
        scope=self._model_scope()
        request_id=uuid.uuid4().hex
        self._model_catalog_request=request_id;self._model_catalog_active=True
        self.model_catalog_status.set('正在读取 ZCode 桌面 Composer 模型目录；不创建会话或调用模型。')
        self._controls()
        def refresh():
            try:
                from control_forge.zcode.desktop_bridge import DesktopBridge
                models=DesktopBridge(scope[2],discovery_path=scope[1] or None).list_models()
                result={'ok':isinstance(models,list) and bool(models),'models':models,'transport':'desktop-native-bridge',
                    'message':'已读取 ZCode 桌面模型目录；未创建会话或调用模型。' if models else 'ZCode 桌面没有返回可用模型，请先在 ZCode 配置后刷新。'}
            except Exception as error:
                result={'ok':False,'models':[],'message':self._safe_text(error,200) if type(error).__name__=='DesktopBridgeError' else '模型目录读取失败（'+type(error).__name__+'）。'}
            self.events.put(('model-catalog-result',{'requestId':request_id,'scope':scope,'result':result}))
        self._background(refresh)

    def _show_model_catalog(self,value):
        if not isinstance(value,dict) or value.get('requestId')!=getattr(self,'_model_catalog_request',None):return
        self._model_catalog_active=False
        self._models=[];self._model_catalog_scope=None
        if tuple(value.get('scope',()))!=self._model_scope():
            self.model_catalog_status.set('后端或工作区已改变，未采用旧目录；请重新刷新模型。');self._populate_model_choices();return
        result=value.get('result') if isinstance(value.get('result'),dict) else {}
        if result.get('ok') is True:
            for row in result.get('models',[]) if isinstance(result.get('models'),list) else []:
                try:selection=validate_model({key:row.get(key) for key in ('providerId','modelId')})
                except (ValueError,AttributeError):continue
                self._models.append({**selection,'label':self._safe_text(row.get('label') or selection['modelId'],150),
                    'providerLabel':self._safe_text(row.get('providerLabel') or row.get('providerName') or selection['providerId'],150),
                    'nativeId':row.get('id'),
                    'available':row.get('available') is True or ('available' not in row and result.get('transport')=='desktop-native-bridge')})
            self._model_catalog_scope=self._model_scope()
        current=result.get('current') or {}
        current_text='；当前 '+str(current.get('providerId',''))+'/'+str(current.get('modelId','')) if current else ''
        self.model_catalog_status.set(self._safe_text(result.get('message') or '模型目录未就绪。',180)+current_text)
        self._populate_model_choices()
        self._sync_desktop_workspace_button()
        window=getattr(self,'settings_window',None)
        try:
            if window and window.winfo_exists():self._queue_fit(window)
        except tk.TclError:pass

    def _populate_model_choices(self):
        providers={}
        for row in getattr(self,'_models',[]):
            if row.get('available'):providers.setdefault(row['providerId'],row.get('providerLabel') or row['providerId'])
        self._provider_choices={'跟随后端当前模型':None}
        self._provider_choices.update({label+' ('+key+')':key for key,label in providers.items()})
        selected=getattr(self,'_model_selection',None) or {}
        provider=getattr(self,'_model_provider_pending',None) or selected.get('providerId')
        display=next((label for label,key in self._provider_choices.items() if key==provider),provider or '跟随后端当前模型')
        self.model_provider_choice.set(display)
        self._model_choices={}
        for row in getattr(self,'_models',[]):
            if row.get('available') and row['providerId']==provider:
                label=row['label']+' ('+row['modelId']+')'
                self._model_choices[label]={key:row[key] for key in ('providerId','modelId')}
        chosen=next((label for label,selection in self._model_choices.items() if selection==selected),
                    '' if getattr(self,'_model_provider_pending',None) else selected.get('modelId','') if provider else '使用后端当前模型')
        self.model_choice.set(chosen)
        for name,values in (('model_provider_combo',tuple(self._provider_choices)),('model_combo',tuple(self._model_choices) if provider else ('使用后端当前模型',))):
            widget=getattr(self,name,None)
            try:
                if widget and widget.winfo_exists():widget.configure(values=values)
            except tk.TclError:pass

    def _choose_model_provider(self):
        if self.model_provider_choice.get() not in self._provider_choices:return
        provider=self._provider_choices.get(self.model_provider_choice.get())
        self._model_provider_pending=provider
        if provider is None:self._model_selection=None
        self._populate_model_choices()
        self._sync_desktop_workspace_button()
        if provider is None:self._persist_settings()
        self._update_saved_status();self._controls()

    def _choose_session_model(self):
        selection=self._model_choices.get(self.model_choice.get())
        if selection is None:return
        self._model_selection=validate_model(selection);self._model_provider_pending=None
        self._persist_settings();self._update_saved_status();self._controls()

    def choose_zcode(self):
        filename=filedialog.askopenfilename(title='选择 ZCode CLI',filetypes=[('ZCode CLI','*.exe *.cmd *.bat *.cjs *.mjs *.js'),('Windows 程序','*.exe'),('命令脚本','*.cmd *.bat'),('Node CLI','*.cjs *.mjs *.js'),('所有文件','*.*')],parent=self.settings_window or self.root)
        if filename:
            self.zcode_path.set(filename)
            self._log('已选择 ZCode CLI；将在点击发送时使用。')

    def probe_zcode_backend(self):
        if getattr(self,'_backend_probe_active',False):return
        if self.sending or self.exporting or self.closing:
            self.backend_probe_status.set('当前正在保存或交接，完成后可检测后端。');return
        command=self.zcode_path.get().strip()
        workspace=self.workspace_value.strip()
        request_id=uuid.uuid4().hex
        self._backend_probe_request=request_id
        self._backend_probe_active=True
        self.backend_probe_status.set('正在检测输入快照：'+self._safe_text(command or '自动识别',180)+'\n仅检查版本与 app-server stdio，不调用模型。')
        self._render_backend_diagnostics()
        self._controls()
        def probe():
            try:
                from control_forge.zcode.zcode_diagnostics import probe_backend
                result=probe_backend(commandPath=command or None,cwd=workspace,timeout_seconds=12)
            except Exception as error:
                result={'ok':False,'phase':'probe','message':'后端检测未完成（'+type(error).__name__+'）；未提交模型任务。'}
            self.events.put(('backend-probe-result',{'requestId':request_id,'input':command,'workspace':workspace,'result':result}))
        self._background(probe)

    def _show_backend_probe_result(self,value):
        if not isinstance(value,dict) or value.get('requestId')!=getattr(self,'_backend_probe_request',None):return
        self._backend_probe_active=False
        result=value.get('result') if isinstance(value.get('result'),dict) else {}
        ok=result.get('ok') is True
        phase=self._safe_text(result.get('phase') or 'unknown',60)
        title='后端检测通过' if ok else '后端检测失败（'+phase+'）'
        lines=[title,'已检测输入：'+self._safe_text(value.get('input') or '自动识别（PATH）',240),
               '已检测工作区：'+self._safe_text(value.get('workspace') or '未选择',280)]
        command=result.get('command')
        if isinstance(command,list) and all(isinstance(part,str) for part in command):
            lines.append('实际启动参数：'+self._safe_text(json.dumps(command,ensure_ascii=False),900))
        lines.append('运行类型：'+self._safe_text(result.get('runtimeType') or '未确认',80)+
                     '；版本：'+self._safe_text(result.get('cliVersion') or '未确认',80)+
                     '；传输：'+self._safe_text(result.get('transport') or '未确认',80))
        lines.append(self._safe_text(result.get('message') or '未收到有效检测结果。',320))
        self.backend_probe_status.set('\n'.join(lines))
        self._render_backend_diagnostics()
        self.status.set(title+'；未调用模型。')
        self._log(title+'；阶段：'+phase+'；未调用模型或改写索引。')
        window=getattr(self,'settings_window',None)
        try:
            if window and window.winfo_exists():self._queue_fit(window)
        except tk.TclError:pass

    def _reset_connection(self):
        self._stop_cross_tab_watcher()
        self.capture_enabled=False;self.current_target=None;self.current_identity=None
        self._main_frame_id=None
        self._capture_stop_ticket=None;self._page_stop_pending=False
        self._page_stop_ready=None
        self._update_saved_status()
        self.capture_status.set('采集未开启');self.status.set('已关闭采集；Chrome 与标签页保持原样。');self.endpoint_entry.configure(state='normal');self._controls()
        requested=getattr(self,'_orb_mode_next',None)
        self._orb_mode_next=None
        if requested and requested != self.capture_mode:
            self.root.after_idle(lambda:self._select_orb_mode(requested))

    def on_close(self):
        if getattr(self, '_freecall', None) and self._freecall.installing:
            self.status.set('微信插件正在安装，请稍后再退出。')
            return
        if self.editor_window:self.status.set('请先保存或取消当前控件修改，再退出。');self.editor_window.lift();return
        if getattr(self,'_bridge_install_active',False):self.status.set('连接桥正在安装，请完成后再退出。');return
        native_detached=self.sending and self._send_state().can_detach_native()
        if self.sending and not native_detached:self.status.set('发送尚未确认接纳，请等待回执后再退出。');return
        if self.connecting:self.status.set('正在连接，请结束后再关闭浮窗。');return
        if self._pending_save_count():self.status.set('正在保存标注，请完成后再退出。');return
        if self.closed or self.closing:return
        if getattr(self, '_freecall', None):
            self._freecall.close()
        self._persist_settings()
        if getattr(self,'_win_picker_window',None):
            self._win_picker_window.close();self._win_picker_window=None
        self.closing=True
        if self._send_timer_job is not None:
            self.root.after_cancel(self._send_timer_job);self._send_timer_job=None
        self.status.set('正在退出采集器；ZCode 原对话任务继续运行，Chrome 保留。' if native_detached else '正在停止采集并退出；Chrome 将保留。')
        self._controls()
        def close():
            if recorder := getattr(self,'_browser_recorder',None):
                self._finish_browser_recording(recorder)
            self._stop_cross_tab_watcher()
            self._disconnect_now()
            self.events.put(('exit-ready',None))
        self._background(close)


    def _background(self, function):
        def run():
            try:
                function()
            except Exception as error:
                self.events.put(('error', sanitize_text(error, 3000)))
            finally:
                self.events.put(('idle', None))
        threading.Thread(target=run, daemon=True).start()


    def _pending_save_count(self):
        with self._save_lock:return len(self._pending_saves)

    def _finish_pending_save(self, token):
        if not token:return
        with self._save_lock:removed=self._pending_saves.pop(token,None) is not None
        if removed:self.events.put(('save-finished',None))

    def _event(self, event, generation=None):
        generation=self.connection_generation if generation is None else generation
        if generation!=self.connection_generation:return
        params=event.get('params') or {}
        if event.get('method')=='Runtime.bindingCalled' and params.get('name')==BINDING:
            payload=params.get('payload','')
            if isinstance(payload,str) and len(payload)<=100000:
                try:message=json.loads(payload)
                except ValueError:message=None
                if isinstance(message,dict) and '_pickerHostBarrier' in message:
                    nonce=message['_pickerHostBarrier']
                    with self._save_lock:barrier=self._save_barriers.get((generation,nonce)) if isinstance(nonce,str) else None
                    if barrier:barrier.set()
                    return
                token=uuid.uuid4().hex
                with self._save_lock:
                    if generation!=self.connection_generation:return
                    self._pending_saves[token]=generation
                event={**event,'_pickerSaveToken':token}
        self.events.put(('cdp',(generation,event)))

    def _saved_page_barrier(self,client,generation):
        """Wait off the Tk thread until preceding save callbacks are admitted."""
        nonce=uuid.uuid4().hex
        barrier=threading.Event()
        with self._save_lock:self._save_barriers[(generation,nonce)]=barrier
        try:
            expression="(() => { if (window !== window.top || typeof window.__cdpControlPickerSave !== 'function') return null; window.__cdpControlPickerSave(JSON.stringify({_pickerHostBarrier:"+json.dumps(nonce)+"})); return location.href; })()"
            response=client.call('Runtime.evaluate',{'expression':expression,'returnByValue':True})
            url=response.get('result',{}).get('value')
            if response.get('exceptionDetails') or not isinstance(url,str):
                raise RuntimeError('未能确认保存通道和当前页面，请重新连接后再整理。')
            if not barrier.wait(10):
                raise RuntimeError('尚未确认此前标注的保存通知，请稍后重试整理。')
            if client is not self.client or generation!=self.connection_generation:
                raise RuntimeError('页面连接已变化，请重新选页后整理。')
            if self._pending_save_count():raise RuntimeError(SAVE_WAIT_MESSAGE)
            return url
        finally:
            with self._save_lock:self._save_barriers.pop((generation,nonce),None)

    @staticmethod
    def _discovered_handoff_url(endpoint,target_id):
        try:
            pages=CDPClient(endpoint).list_pages()
        except (CDPError,ValueError) as error:
            raise RuntimeError('无法确认原页签的当前地址，请检查 Chrome 和 CDP 连接后重试。') from error
        for page in pages:
            if page.get('id')==target_id and page.get('url'):
                return page['url']
        raise RuntimeError('找不到原页签，请在 Chrome 打开实际结果页后刷新选页，再交接。')


    def _handle_cdp(self, event):
        method = event.get('method')
        params = event.get('params') or {}
        if method == 'Runtime.bindingCalled' and params.get('name') == STOP_BINDING:
            self._stop_capture_from_banner(params.get('payload'))
        elif method == 'Runtime.bindingCalled' and params.get('name') == JEV_STATE_BINDING:
            session = getattr(self, '_cross_tab_session', None)
            if session is not None:
                try:
                    data = json.loads(params.get('payload') or '{}')
                    if isinstance(data, dict) and 'jevCapture' in data:
                        session.set_jev_capture(bool(data['jevCapture']))
                except ValueError:
                    pass
        elif method == 'Runtime.bindingCalled' and params.get('name') == BINDING:
            token=event.get('_pickerSaveToken')
            with self._save_lock:admitted=self._pending_saves.get(token)==self.connection_generation
            if (not self.client or not self.client.connected
                    or not self.capture_enabled and not (admitted and getattr(self,'_page_stop_pending',False))):
                self._finish_pending_save(token)
                return
            payload = params.get('payload', '')
            if not isinstance(payload, str) or len(payload) > 100000:
                self._log('忽略无效采集资料。')
                self._finish_pending_save(token)
                return
            self.status.set(SAVE_WAIT_MESSAGE)
            frame=event.get('_pickerFrame')
            def save():
                try:
                    if frame is None:
                        self._save_binding(payload,params.get('executionContextId'))
                    else:
                        self._save_binding(payload,frame.context_id,frame=frame)
                finally:self._finish_pending_save(token)
            self._background(save)
        elif method == 'CDP.disconnected' and not params.get('intentional'):
            self._log('浏览器连接已断开：' + str(params.get('reason', '')))
            session=getattr(self,'_cross_tab_session',None)
            if session and params.get('reason')=='target_closed' and not self.closing and not self._page_stop_pending:
                # Chrome can close the page socket before the browser sends Target.targetDestroyed.
                action=session.on_target_destroyed(params.get('targetId'))
                if action and self._handle_cross_tab_follow(action):return
                if self._cross_tab_following or self._pending_cross_tab_follow:return
            self._reset_connection()
        elif method == 'Page.frameNavigated':
            frame = params.get('frame') or {}
            if not frame.get('parentId') and self.current_target:
                self._main_frame_id=frame.get('id')
                url=frame.get('url')
                fragment=frame.get('urlFragment')
                if url and '#' not in url and isinstance(fragment,str) and fragment.startswith('#'):
                    url+=fragment
                self._on_main_page_navigation(url)
        elif method == 'Page.navigatedWithinDocument':
            main_frame=getattr(self,'_main_frame_id',None)
            if main_frame and params.get('frameId')==main_frame:
                self._on_main_page_navigation(params.get('url'))

    def _on_main_page_navigation(self,url):
        if not self.current_target or not isinstance(url,str) or not url:return
        session=getattr(self,'_cross_tab_session',None)
        if session:
            session.record_navigation(self.current_target['id'],url)
        self._remember_current_url(url)
        current=identity(url)
        if (self.capture_enabled and self.current_identity and current != self.current_identity
                and (current[0] not in {'http','https'} or current[:2] != self.current_identity[:2])):
            self._log('已跨站点，暂停采集；核对新页面后可重新开启。')
            client,generation=self.client,self.connection_generation
            self._background(lambda: self._set_mode(False,expected=(client,generation)))
        elif self.capture_enabled:
            self.current_identity=current
            if getattr(self, '_orb', None) and self.client:
                self._push_web_highlight(self.client, self.connection_generation)

    def _stop_capture_from_banner(self,payload):
        ticket=getattr(self,'_capture_stop_ticket',None)
        client,generation=self.client,self.connection_generation
        if not ticket or not client or not client.connected or not isinstance(payload,str) or len(payload)>300:return
        try:request=json.loads(payload)
        except ValueError:return
        if request!={'schemaVersion':1,'reason':'user-stop','source':'banner','ticket':ticket}:return
        self._capture_stop_ticket=None
        self._page_stop_pending=True
        self._page_stop_ready=None
        self.status.set('正在停止本页采集…')
        def stop():
            try:self._set_mode(False,expected=(client,generation))
            finally:self.events.put(('page-stop-finished',(client,generation)))
        self._background(stop)


    def _finish_page_stop_if_ready(self):
        expected=getattr(self,'_page_stop_ready',None)
        if not getattr(self,'_page_stop_pending',False) or expected is None:return
        if expected!=(self.client,self.connection_generation):return
        if self._pending_save_count():
            self.status.set('正在保存已接收的标注，完成后断开本页采集…')
            return
        self.disconnect()


    def _refresh_pages_backend(self):
        endpoint = self.endpoint.get().strip()
        self._page_refresh_active=True;self._page_refresh_endpoint=endpoint
        def refresh():
            try:
                client = CDPClient(endpoint)
                pages = [page for page in client.list_pages() if urlsplit(page.get('url', '')).scheme in {'http', 'https', 'file'}]
                active_id=self._active_refresh_target(endpoint,pages) if len(pages)>1 else None
                self.events.put(('pages-result', {'endpoint':endpoint,'pages':pages,'activeTargetId':active_id}))
            except Exception as error:
                raise RuntimeError('尚未找到可连接的浏览器。可先点击“启动专用 Chrome”；若已启动，请检查 CDP 地址。') from error
            finally:self.events.put(('pages-refresh-finished',endpoint))
        self._background(refresh)

    @staticmethod
    def _active_refresh_target(endpoint,pages):
        def read_visibility(page):
            client=CDPClient(endpoint)
            client.http_timeout=1.5
            try:
                client.connect(page)
                response=client.call('Runtime.evaluate',{'expression':'[document.visibilityState, document.hasFocus()]',
                                                         'returnByValue':True},timeout=1.5)
                value=response.get('result',{}).get('value')
                return tuple(value) if isinstance(value,list) and len(value)==2 else None
            except (CDPError,ValueError):
                return None
            finally:client.close()

        with ThreadPoolExecutor(max_workers=min(6,len(pages))) as pool:
            states=list(pool.map(read_visibility,pages))
        focused=[page['id'] for page,state in zip(pages,states) if state==('visible',True)]
        if len(focused)==1:return focused[0]
        visible=[page['id'] for page,state in zip(pages,states) if state and state[0]=='visible']
        if not focused and None not in states and len(visible)==1:return visible[0]
        return None


    def choose_chrome(self):
        filename = filedialog.askopenfilename(title='选择已有 Google Chrome 程序', filetypes=[('Google Chrome', 'chrome.exe'), ('可执行文件', '*.exe')], parent=self.root)
        if filename:
            self.chrome_path.set(filename)
            self._log('已选择 Chrome 程序路径；点击启动按钮生效。')


    def choose_chrome_profile(self):
        profile=PickerSettings.choose_chrome_profile(self.chrome_profile_path.get().strip())
        directory=filedialog.askdirectory(title='选择专用 Chrome 用户资料根目录',
            initialdir=str(profile if profile.is_dir() else profile.parent),mustexist=False,parent=self.settings_window or self.root)
        if directory:
            self.chrome_profile_path.set(directory)
            self._log('已选择专用 Chrome 资料目录；保存后用于新启动，已有浏览器与资料保持原样。')


    def _browser_message(self,message):
        self.status.set(message)
        if hasattr(self,'browser_feedback'):
            self.browser_feedback.set(message)

    def check_browser(self):
        if self._browser_action_busy() or self.connecting or getattr(self,'_browser_recorder',None):return
        raw=self.endpoint.get().strip()
        try:
            endpoint=normalize_cdp_endpoint(raw)
        except BrowserLaunchError as error:
            self._browser_message(str(error))
            return
        self._cdp_check_active=True
        self._browser_message('正在检测 CDP 连接…')
        self._controls()
        def check():
            stage='地址没有响应，请确认端口或打开 Chrome'
            try:
                with CDPClient(endpoint) as client:
                    pages=client.list_pages()
                    stage='页签列表可读，但浏览器 WebSocket 连接失败'
                    client.connect_browser()
                    client.call('Browser.getVersion',timeout=3)
                    count=sum(is_ordinary_http_url(page.get('url','')) for page in pages)
                    message=(f'CDP 可用，发现 {count} 个普通网页。保存后点「开始采集」。'
                             if count else 'CDP 可用，尚无普通网页。请在这个 Chrome 中打开 HTTP(S) 网页。')
            except Exception:
                message=f'{endpoint} 检测失败。{stage}。'
            self.events.put(('cdp-checked',(raw,message)))
        self._background(check)

    def launch_browser(self):
        if not self._reload_browser_settings():return
        if self._browser_action_busy():return
        endpoint = self.endpoint.get().strip()
        chrome = self.chrome_path.get().strip() or None
        try:
            saved=clean_settings({'schemaVersion':1,'chromeProfileDir':self.chrome_profile_path.get()})
            profile=PickerSettings.choose_chrome_profile(saved.get('chromeProfileDir'))
        except SettingsError as error:
            self._browser_message(str(error));return
        index=self.page_combo.current()
        selected=self.current_target if self.client and self.client.connected else self.pages[index] if 0<=index<len(self.pages) else None
        target_id=selected.get('id') if selected else None
        self.launch_button.configure(state='disabled')
        self._browser_launch_active=True
        self._browser_message('正在查找现有 Chrome，未运行时将启动专用浏览器…')
        if getattr(self,'settings_window',None):self._controls()
        def launch():
            try:
                result = launch_or_reuse(endpoint, profile, chrome,target_id=target_id)
                self.events.put(('browser-started', result))
            except BrowserLaunchError as error:
                self.events.put(('browser-launch-error',str(error)))
            finally:
                self.events.put(('browser-launch-finished', None))
        self._background(launch)


    def connect_page(self):
        if self.connecting or (self.client and self.client.connected) or getattr(self,'_page_stop_pending',False) or self._pending_save_count():
            return
        index = self.page_combo.current()
        if index < 0 or index >= len(self.pages):
            self.status.set('请先刷新并明确选中目标网页。')
            return
        target = dict(self.pages[index])
        endpoint = self.endpoint.get().strip()
        if getattr(self,'_pages_endpoint',None) not in (None,endpoint):
            self.status.set('CDP 地址已变化，请刷新后重新选择网页。')
            return
        self.status.set('正在连接所选页面…')
        self.connecting = True
        self.connection_generation += 1
        generation = self.connection_generation
        self.connect_button.configure(state='disabled')
        self.refresh_button.configure(state='disabled')
        def connect():
            try:
                self._disconnect_now()
                self.client = self._connect_capture_client(endpoint,target,generation)
                self.events.put(('connected', target))
                self._start_cross_tab_watcher(endpoint, target)
                self._set_mode(True)
            except Exception:
                self._disconnect_now()
                self.events.put(('disconnected', generation))
                raise
            finally:
                self.events.put(('connect-finished', None))
        self._background(connect)

    def _connect_capture_client(self, endpoint, target, generation):
        client=CDPClient(endpoint)
        frames=FramePicker(client)
        def forward(event):
            forwarded=frames.forward(event)
            if forwarded is not None:
                self._event(forwarded,generation)
        client.on_event=forward
        client.frame_picker=frames
        try:
            client.connect(target)
            client.call('Runtime.enable')
            client.call('Page.enable')
            frame=client.call('Page.getFrameTree').get('frameTree',{}).get('frame',{})
            target['_mainFrameId']=frame.get('id')
            client.capture_root_id=frame.get('id')
            if frame.get('url'):target['url']=frame['url']
            for binding in (BINDING,STOP_BINDING,JEV_STATE_BINDING):
                client.call('Runtime.addBinding',{'name':binding})
        except Exception:
            client.close()
            raise
        return client

    def _start_cross_tab_watcher(self, endpoint, target):
        if getattr(self, '_cross_tab_session', None) is not None or not isinstance(target, dict) or not target.get('id'):
            return
        session = CrossTabSession(target['id'], target.get('url', ''), target.get('title', ''), jev_capture=True)
        self._cross_tab_session = session
        self._recording_endpoint = endpoint
        try:
            watcher=BrowserTargetWatcher(endpoint,lambda event:self.events.put(('cross-tab-target',(session,event))))
            watcher.start()
            self._target_watcher=watcher
            self._log('已启动浏览器级跨页监听：点击弹出的新页签将自动接续采集。')
        except CDPError as error:
            self._log('跨页监听未启动：'+self._safe_text(error,130))

    def _stop_cross_tab_watcher(self, *, persist=True):
        watcher, self._target_watcher = getattr(self, '_target_watcher', None), None
        session, self._cross_tab_session = getattr(self, '_cross_tab_session', None), None
        self._cross_tab_following = False
        self._pending_cross_tab_follow = None
        if watcher is not None:
            watcher.close()
        if persist and session is not None:
            endpoint = getattr(self,'_recording_endpoint',None)
            self._archive_capture_session(portable_session(session.snapshot(),endpoint),endpoint)

    def _archive_capture_session(self,snapshot,endpoint):
        has_activity=any(row['type'] in ('tab-transition','capture-recorded') for row in snapshot['events'])
        directory=getattr(self,'workspace_value','').strip()
        if not has_activity or not directory:
            return
        try:
            root=Path(directory).expanduser().resolve()
            self._last_capture_session=(root,endpoint,snapshot)
            latest=(root/'.handoffs'/'cross-tab-latest.json').resolve()
            own=(root/'.handoffs'/'capture-sessions'/(snapshot['sessionId']+'.json')).resolve()
            if not latest.is_relative_to(root) or not own.is_relative_to(root):
                raise OSError('会话路径超出资料目录。')
            own.parent.mkdir(parents=True, exist_ok=True)
            archive=json.dumps(snapshot,ensure_ascii=False,indent=2)+'\n'
            atomic_write(own,archive)
            atomic_write(latest,archive)
        except OSError:
            pass

    def _resume_cross_tab_follow(self):
        action=getattr(self,'_pending_cross_tab_follow',None)
        if not action:return False
        self._pending_cross_tab_follow=None
        return self._handle_cross_tab_follow(action)

    def _handle_cross_tab_follow(self, action):
        session = getattr(self, '_cross_tab_session', None)
        if not session or not isinstance(action, dict) or action.get('sessionId') != session.session_id:
            return False
        if self.closing or self.closed or getattr(self, '_page_stop_pending', False):
            return False
        to_id = action.get('toTargetId')
        if not to_id:return False
        self._pending_cross_tab_follow=None
        if self.connecting:
            self._pending_cross_tab_follow=action
            return True
        if not self.capture_enabled:return False
        client=getattr(self,'client',None)
        if self.current_target and self.current_target.get('id')==to_id and client and client.connected:
            return False
        with self._save_lock:
            if self._pending_saves:
                self._pending_cross_tab_follow=action
                return True
            self.connection_generation+=1
            generation=self.connection_generation
        endpoint = self.endpoint.get().strip()
        reason = action.get('reason') or 'popup-opened'
        self._cross_tab_following = True
        self.connecting = True
        self.connect_button.configure(state='disabled')
        self.refresh_button.configure(state='disabled')
        self.status.set('弹窗已关闭，正在切回原页签继续采集…' if reason == 'popup-closed-return' else '检测到新弹出页签，正在自动接续采集…')
        def follow():
            closed_id=error=None
            discovery=CDPClient(endpoint)
            try:
                if client and client.connected:
                    # The page and browser sockets can deliver the last toggle in either order.
                    try:
                        state=client.call('Runtime.evaluate', {
                            'expression':'window.__cdpControlPicker?.state().jevCapture', 'returnByValue':True
                        },timeout=1).get('result',{}).get('value')
                        if isinstance(state,bool):session.set_jev_capture(state)
                    except CDPError:
                        pass
                self._disconnect_now()
                discovered=discovery.list_pages()
                pages=[p for p in discovered if urlsplit(p.get('url','')).scheme in {'http','https','file'}]
                target=next((dict(p) for p in pages if p.get('id')==to_id),None)
                if target is None:
                    if not any(p.get('id')==to_id for p in discovered):closed_id=to_id
                    raise RuntimeError('找不到可以继续采集的页签，请刷新选页。')
                self.client=self._connect_capture_client(endpoint,target,generation)
                self._set_mode(True,preserve_jev=session.jev_capture,
                               attachment={'target':target,'pages':pages,'reason':reason})
            except Exception as failure:
                error=sanitize_text(failure,3000)
                self._disconnect_now()
                try:
                    if not closed_id and not any(p.get('id')==to_id for p in discovery.list_pages()):closed_id=to_id
                except CDPError:
                    pass
            finally:
                self.events.put(('cross-tab-follow-finished',(closed_id,error)))
        self._background(follow)
        return True


    def _disconnect_now(self,*,expected=None):
        with self._capture_mode_lock:
            if expected is not None and expected!=(self.client,self.connection_generation):return False
            client, self.client = self.client, None
            self._capture_stop_ticket=None
            if client:
                try:
                    if frames := getattr(client,'frame_picker',None):
                        frames.stop(DISABLE_PICKER)
                    if self.init_script_id:
                        client.call('Page.removeScriptToEvaluateOnNewDocument', {'identifier': self.init_script_id}, timeout=2)
                    client.call('Runtime.evaluate', {'expression': DISABLE_PICKER, 'returnByValue': True}, timeout=2)
                except Exception:
                    pass
                client.close()
            self.init_script_id = None
            return True


    def disconnect(self, *, select_after=None):
        if getattr(self,'capture_mode','web')=='win':
            if getattr(self,'_win_picker_window',None):
                self._win_picker_window.close()
                self._win_picker_window=None
            self._controls()
            return
        with self._save_lock:
            if self._pending_saves:
                self.status.set(SAVE_WAIT_MESSAGE)
                return
            client=self.client
            self.connection_generation += 1
            generation=self.connection_generation
        self._capture_stop_ticket=None;self._page_stop_pending=True;self._page_stop_ready=None
        self.status.set('正在停止采集并断开所选网页…')
        self._controls()
        def disconnect():
            if self._disconnect_now(expected=(client,generation)):
                self.events.put(('disconnected', (generation,select_after) if select_after else generation))
        self._background(disconnect)


    def _set_mode(self, enabled, *, expected=None, preserve_jev=True, attachment=None):
        with self._capture_mode_lock:
            current=(self.client,self.connection_generation)
            if expected is not None and expected!=current:return
            client,generation=current
            url=self._set_connected_mode(enabled,client,preserve_jev=preserve_jev)
            if attachment:self.events.put(('cross-tab-attached',attachment))
            self.events.put(('capture-mode',(generation,enabled,url)))

    def _sync_live_security_policy(self):
        recorder=getattr(self,'_browser_recorder',None)
        if recorder is not None:
            threading.Thread(target=recorder.set_sensitive_policy,args=(self.block_sensitive_capture.get(),),daemon=True).start()
            return
        client=getattr(self,'client',None)
        if not client or not client.connected or not getattr(self,'capture_enabled',False):return
        block=bool(self.block_sensitive_capture.get()) if hasattr(self,'block_sensitive_capture') else True
        expr=f'window.__CDP_PICKER_BLOCK_SENSITIVE__ = {"true" if block else "false"}; window.__cdpControlPicker && window.__cdpControlPicker.setSecurityPolicy({{blockSensitive: {"true" if block else "false"}}})'
        def push():
            try:
                client.call('Runtime.evaluate',{'expression':expr,'returnByValue':True},timeout=2)
                if frames := getattr(client,'frame_picker',None):
                    frames.evaluate(expr)
            except Exception:pass
        threading.Thread(target=push,daemon=True).start()

    def _set_connected_mode(self,enabled,client,*,preserve_jev=True):
        if not client or not client.connected:
            raise RuntimeError('请先连接指定页面。')
        self._capture_stop_ticket=None
        if self.init_script_id:
            client.call('Page.removeScriptToEvaluateOnNewDocument', {'identifier': self.init_script_id})
            self.init_script_id = None
        url=None
        if enabled:
            ticket=uuid.uuid4().hex
            self._capture_stop_ticket=ticket
            jev_rules_json=json.dumps(_read_jev_rules(self),ensure_ascii=False)
            auto_jev_js='true' if preserve_jev else 'false'
            highlight_js='true' if getattr(self, '_hover_highlight', True) else 'false'
            block_sensitive_js='true' if (bool(self.block_sensitive_capture.get()) if hasattr(self,'block_sensitive_capture') else True) else 'false'
            origin=client.call('Runtime.evaluate',{'expression':'location.origin','returnByValue':True}).get('result',{}).get('value')
            if not isinstance(origin,str):
                raise RuntimeError('未确认当前网页来源，无法开启采集。')
            picker_js=SCRIPT.read_text(encoding='utf-8')
            source=(f'if (window === window.top && location.origin === {json.dumps(origin)}) {{ window.__CDP_PICKER_AUTO_ENABLE__ = true; '
                    f'window.__CDP_PICKER_AUTO_JEV__ = {auto_jev_js}; '
                    'window.__CDP_PICKER_JEV_CLICKS_ONLY__ = true; window.__CDP_PICKER_RECORD_INPUT_INTENT__ = true; window.__CDP_PICKER_HIDE_BANNER__ = true; '
                    f'window.__CDP_PICKER_HOVER_HIGHLIGHT__ = {highlight_js}; '
                    f'window.__CDP_PICKER_BLOCK_SENSITIVE__ = {block_sensitive_js}; '
                    f'window.__CDP_PICKER_STOP_TICKET__ = {json.dumps(ticket)}; '
                    f'window.__CDP_PICKER_JEV_RULES__ = {jev_rules_json}; }}\n'+picker_js)
            self.init_script_id = client.call('Page.addScriptToEvaluateOnNewDocument', {'source': source})['identifier']
            result = client.call('Runtime.evaluate', {'expression': source, 'returnByValue': True})
            enabled_result = client.call('Runtime.evaluate', {'expression': 'window.__cdpControlPicker.state()', 'returnByValue': True})
            if result.get('exceptionDetails') or enabled_result.get('exceptionDetails'):
                raise RuntimeError('页面采集层未能初始化。')
            state = enabled_result.get('result', {}).get('value')
            if not isinstance(state, dict) or state.get('enabled') is not True or state.get('jevCapture') is not preserve_jev:
                raise RuntimeError('页面没有确认采集开启，请核对目标网页。')
            probe = client.call('Runtime.evaluate', {'expression': "(() => { const h=document.getElementById('__cdp_control_picker_root__'); return window===window.top && h && h.isConnected && getComputedStyle(h).position==='fixed' && h.getBoundingClientRect().width>0 ? location.href : null; })()", 'returnByValue': True})
            url=probe.get('result', {}).get('value')
            if probe.get('exceptionDetails') or not isinstance(url,str) or not url:
                client.call('Runtime.evaluate', {'expression': DISABLE_PICKER, 'returnByValue': True})
                raise RuntimeError('网页采集层未显示，请换普通主页面后再试。')
            if frames := getattr(client,'frame_picker',None):
                try:
                    frames.start(client.capture_root_id,origin,picker_js,{
                        '__CDP_PICKER_AUTO_ENABLE__':True,
                        '__CDP_PICKER_AUTO_JEV__':preserve_jev,
                        '__CDP_PICKER_JEV_CLICKS_ONLY__':True,
                        '__CDP_PICKER_RECORD_INPUT_INTENT__':True,
                        '__CDP_PICKER_HIDE_BANNER__':True,
                        '__CDP_PICKER_HOVER_HIGHLIGHT__':highlight_js=='true',
                        '__CDP_PICKER_BLOCK_SENSITIVE__':block_sensitive_js=='true',
                        '__CDP_PICKER_JEV_RULES__':json.loads(jev_rules_json),
                    })
                except CDPError as error:
                    self._log('iframe 采集未启动：'+self._safe_text(error,130))
        else:
            if frames := getattr(client,'frame_picker',None):
                frames.stop(DISABLE_PICKER)
            response=client.call('Runtime.evaluate', {'expression': DISABLE_PICKER, 'returnByValue': True})
            if response.get('exceptionDetails'):
                raise RuntimeError('页面未确认停止采集，请使用主窗“关闭”。')
        return url


    def toggle_capture(self):
        if getattr(self,'_page_stop_pending',False):return
        enabled = not self.capture_enabled
        expected=(self.client,self.connection_generation)
        self._background(lambda: self._set_mode(enabled,expected=expected))


    def _workspace(self):
        selected = Path(self.workspace_value.strip()).expanduser().resolve()
        if not self.workspace_value.strip():
            raise RuntimeError('请指定记录保存目录。')
        source = skill_source()
        if not (source / 'SKILL.md').is_file():
            raise RuntimeError('交付包缺少配套 CDP skill，请使用完整包。')
        durable = selected / '.capture-kit' / 'cdp-page-contract'
        learning_source=source.parent/'cdp-learn-and-verify'
        learning_durable=durable.parent/'cdp-learn-and-verify'
        runtime_source=source.parent/'cdp-browser-runtime'
        runtime_durable=durable.parent/'cdp-browser-runtime'
        exploration_source=source.parent/'cdp-light-explore'
        exploration_durable=durable.parent/'cdp-light-explore'
        launcher_ref=Path('scripts/run-job.ps1')
        launcher=runtime_durable/launcher_ref
        binding=launcher.with_name('runtime.local.json')
        if not (learning_source/'SKILL.md').is_file():
            raise RuntimeError('交付包缺少 CDP 学习验证技能，请使用完整新版。')
        if not (exploration_source/'SKILL.md').is_file():
            raise RuntimeError('交付包缺少原生 CDP 探索技能，请使用完整新版。')
        skill_copies=[(source,durable),(learning_source,learning_durable),
                      (exploration_source,exploration_durable)]
        has_runtime=(runtime_source/'SKILL.md').is_file() and (runtime_source/launcher_ref).is_file()
        if has_runtime:
            skill_copies.append((runtime_source,runtime_durable))
        delivery_source=source.parent/'cdp-service-delivery'
        if (delivery_source/'SKILL.md').is_file():
            skill_copies.append((delivery_source,durable.parent/delivery_source.name))
        with self._workspace_lock:
            if has_runtime and not binding.resolve().is_relative_to(selected):
                raise RuntimeError('项目 CDP 工具登记位置超出记录目录。')
            if (selected not in self._prepared_workspaces or
                    (has_runtime and not launcher.is_file()) or any(not (path/'SKILL.md').is_file() for _,path in skill_copies)):
                durable.parent.mkdir(parents=True, exist_ok=True)
                for source_path,destination in skill_copies:
                    shutil.copytree(source_path,destination,dirs_exist_ok=True)
                self._prepared_workspaces.add(selected)
            if has_runtime:
                local_runtime=json.dumps({'schemaVersion':1,'command':cdp_runtime_command()},ensure_ascii=False)+'\n'
                installed=binding.read_bytes() if binding.is_file() and binding.stat().st_size<=16384 else None
                if installed!=local_runtime.encode('utf-8'):
                    atomic_write(binding,local_runtime)
        return Workspace(selected, skill_path=durable / 'SKILL.md')


    def _save_binding(self, payload, context_id, *, frame=None, source=None):
        card = json.loads(payload)
        if source is None:
            client,target,session=self.client,getattr(self,'current_target',None),getattr(self,'_cross_tab_session',None)
        else:
            client,target,session=source
        if not isinstance(card, dict) or not client:
            raise RuntimeError('采集资料格式错误。')
        token = (card.get('ephemeral') or {}).get('elementToken')
        control = card.get('control') or {}
        if frame is not None:
            frames=client.frame_picker
            control['frameChain']=frames.describe(frame)
            enclosing=page_identity(frame.root_url)
            card['page']={**enclosing,'title':(target or {}).get('title') or '',
                          'frameId':frame.frame_id}
        elif source is not None:
            card['page']={**page_identity(target['url']),'title':target.get('title','')}
        execution={'session_id':frame.session_id} if frame is not None and frame.session_id is not None else {}
        auto_click = (control.get('nameSource') == 'jev-auto-capture' and
                      (control.get('jev') or {}).get('trigger') in ('left-click','parameter-input'))
        if token:
            try:
                guard='window.__CDP_PICKER_FRAME__ === true' if frame is not None else 'window === window.top'
                expression = guard + ' && window.__cdpControlPicker._resolveElement(' + json.dumps(token) + ')'
                args = {'expression': expression, 'returnByValue': False, 'objectGroup': 'control-picker'}
                if context_id:
                    args['contextId'] = context_id
                resolved = client.call('Runtime.evaluate', args, **execution)
                value = resolved.get('result', {})
                if value.get('value') is False:
                    raise ValueError('浏览器采集仅支持主页面控件或已确认所属 iframe 的控件。')
                object_id = None if resolved.get('exceptionDetails') else value.get('objectId')
                if not object_id and not auto_click:
                    raise ValueError('控件已失效或不在主页面，请重新按 Alt＋右键采集。')
                if object_id:
                    ax = client.call('Accessibility.getPartialAXTree', {'objectId': object_id, 'fetchRelatives': False}, **execution)
                    nodes = ax.get('nodes') or []
                    if nodes:
                        role = (nodes[0].get('role') or {}).get('value')
                        name = (nodes[0].get('name') or {}).get('value')
                        if role:
                            card.setdefault('control', {})['role'] = {'value': role, 'source': 'cdp-accessibility'}
                        if name:
                            card.setdefault('control', {})['accessibleName'] = name
                client.call('Runtime.releaseObjectGroup', {'objectGroup': 'control-picker'}, **execution)
            except ValueError:
                raise
            except Exception:
                pass  # DOM hints remain labelled as hints; never claim an AX result.
        else:
            raise ValueError('采集资料缺少当前控件身份，请重新按 Alt＋右键采集。')
        card.setdefault('page', {})['targetId'] = target.get('id') if target else ''
        record = self._workspace().save_capture(card)
        if session is not None:
            jev_info = (record.get('control') or {}).get('jev') or {}
            session.record_capture(
                (record.get('page') or {}).get('targetId') or '',
                record.get('captureId') or '',
                jev_kind=jev_info.get('kind'),
                trigger=jev_info.get('trigger'),
                # The browser-wide dispatcher admits events in wire order. The card
                # retains the browser timestamp alongside that observed timeline.
                occurred_at=record.get('createdAt') if source is None else None,
                url=(record.get('page') or {}).get('url'),
            )
        self.events.put(('saved', record))


    def choose_workspace(self):
        folder = filedialog.askdirectory(title='选择固定学习资料目录', parent=self.settings_window or self.root)
        if folder:
            self.workspace_path.set(folder)
            self.status.set('已选择学习目录。点击“保存并完成”后切换。')


def _run_picker_request(request_path,output_path):
    """One bounded file request for the no-console packaged application."""
    from control_forge.picker_cli import MAX_REQUEST_BYTES, MAX_RESPONSE_BYTES, dispatch, parse_request
    request_path=Path(request_path).expanduser().resolve()
    output_path=Path(output_path).expanduser().resolve()
    if request_path==output_path:
        raise ValueError('请求和结果必须使用不同文件。')
    request_id=None
    try:
        with request_path.open('rb') as stream:data=stream.read(MAX_REQUEST_BYTES+1)
        request=parse_request(data)
        response=dispatch(request,PickerSettings())
    except (OSError,ValueError,RecursionError) as error:
        response={'id':request_id,'ok':False,'error':{
            'code':getattr(error,'code','invalid-request'),
            'message':str(error) if isinstance(error,ValueError) and hasattr(error,'code') else '无法读取有效的请求文件。'}}
    except Exception:
        response={'id':request_id,'ok':False,'error':{'code':'internal-error','message':'请求未能完成。'}}
    try:
        content=json.dumps(response,ensure_ascii=False,allow_nan=False,separators=(',',':'))+'\n'
        if len(content.encode('utf-8'))>MAX_RESPONSE_BYTES:raise ValueError
    except (TypeError,ValueError,RecursionError):
        response={'id':None,'ok':False,'error':{'code':'internal-error','message':'请求结果过大或无法编码。'}}
        content=json.dumps(response,ensure_ascii=False,indent=2)+'\n'
    atomic_write(output_path,content)
    return response


def main(argv=None):
    arguments=list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0]=='--service-library':
        from control_forge.service_library import main as service_library_main
        return service_library_main(arguments[1:])
    if arguments and arguments[0]=='--cli':
        from control_forge.picker_cli import main as picker_cli_main
        return picker_cli_main(arguments[1:])
    parser = argparse.ArgumentParser(description=__doc__,
        epilog='Use --cli --help for picker commands or --service-library --help for service registry commands.')
    parser.add_argument('--workspace', type=Path)
    parser.add_argument('--endpoint', help='Override the saved loopback CDP address for this launch.')
    parser.add_argument('--smoke-test', type=Path, help='Create the UI without connecting, write a startup report, then exit.')
    parser.add_argument('--package-check', type=Path, help='Verify bundled resources without opening a window.')
    parser.add_argument('--prepare-chrome', type=Path, help='Prepare optional Chrome for Testing and write a JSON result.')
    parser.add_argument('--backend-check',type=Path,help='Write a no-model CLI transport diagnostic without opening a window.')
    parser.add_argument('--desktop-check',type=Path,help='Read native desktop bridge health/models without opening a window or requesting permission.')
    parser.add_argument('--desktop-bridge',type=Path,help='Explicit desktop bridge discovery file; never a token value.')
    parser.add_argument('--zcode-cli',help='ZCode CLI command name or exe/cmd/bat/cjs/mjs/js path; blank auto-detects.')
    parser.add_argument('--cdp-task',type=Path,help='Run one scoped CDP task without opening a window.')
    parser.add_argument('--picker-request',type=Path,help='Run one picker backend JSON request without opening a window.')
    parser.add_argument('--output',type=Path,help='Structured JSON result for --cdp-task or --picker-request (stdout is not required).')
    args = parser.parse_args(arguments)
    if sum(bool(mode) for mode in (args.backend_check,args.desktop_check,args.cdp_task,args.picker_request,args.package_check,args.smoke_test,args.prepare_chrome))>1:
        parser.error('Choose only one diagnostic or task mode')
    if args.output and not (args.cdp_task or args.picker_request):parser.error('--output is only valid with --cdp-task or --picker-request')
    if args.picker_request:
        if not args.output:parser.error('--picker-request requires --output')
        try:result=_run_picker_request(args.picker_request,args.output)
        except (OSError,ValueError):parser.error('Cannot write --output, or request and output are the same file')
        raise SystemExit(0 if result.get('ok') is True else 2)
    if args.prepare_chrome:
        if not args.prepare_chrome.parent.is_dir():parser.error('--prepare-chrome report directory must already exist')
        from control_forge.browser.chrome_setup import prepare_optional_chrome
        result = {'status': 'preparing', 'message': '正在从 Google 准备完整的桌面 Chrome。'}
        def save_chrome_result():
            atomic_write(args.prepare_chrome, json.dumps(result, ensure_ascii=False, indent=2) + '\n')
        save_chrome_result()
        try:
            result = prepare_optional_chrome(optional_chrome_directory().parents[1])
            result['message'] = '专用 Chrome 已准备好。回到采集器点「启动 Chrome」。'
        except Exception as error:
            message = str(error) if isinstance(error, ValueError) else '请检查 Google 下载地址的网络访问和便携目录写权限。'
            result = {'status': 'failed', 'message': sanitize_text(message, 250), 'errorType': type(error).__name__}
        save_chrome_result()
        raise SystemExit(2 if result['status'] == 'failed' else 0)
    if args.desktop_check:
        if not args.desktop_check.parent.is_dir():parser.error('--desktop-check report directory must already exist')
        report={'pickerVersion':VERSION,'transport':'zcode-native-extension-host','ok':False,
                'modelCalled':False,'sessionCreated':False,'permissionRequested':False,'openedWindow':False,
                'permissionScope':'read-only-health-observation-no-grant-request'}
        try:
            saved=PickerSettings().load() if args.workspace is None or args.desktop_bridge is None else {}
            workspace=PickerSettings.choose_workspace(args.workspace,saved.get('workspaceDir'),default_workspace())
            discovery=args.desktop_bridge or saved.get('desktopBridgeFile') or None
            from control_forge.zcode.desktop_bridge import DesktopBridge
            bridge=DesktopBridge(workspace,discovery_path=discovery)
            health=bridge.health()
            if not isinstance(health,dict):raise SettingsError('桌面 health 返回结构未知。')
            report.update(nativeSessions=health.get('nativeSessions'),authorized=health.get('authorized'))
            if health.get('nativeSessions') is not True or health.get('transport')!='zcode-extension-host':
                report['phase']='incompatible'
                raise SettingsError('桌面尚未提供已确认的原生会话接口。')
            models=bridge.list_models()
            if not isinstance(models,list):raise SettingsError('桌面模型目录结构未知。')
            report.update(ok=True,phase='ready',modelCount=len(models),**{key:health[key] for key in ('workspacePath','applicationVersion','version') if key in health})
            report['message']='原生会话接口与模型目录只读检测通过；授权状态以 authorized 字段为准，发送前仍需连接并授权。'
        except Exception as error:
            report.update(phase=report.get('phase') or 'connect',message=sanitize_text(error,220) if isinstance(error,SettingsError) or type(error).__name__=='DesktopBridgeError' else '桌面桥检测失败（'+type(error).__name__+'）。')
        try:args.desktop_check.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        except OSError:parser.error('Cannot write --desktop-check report')
        raise SystemExit(0 if report['ok'] else 2)
    if args.backend_check:
        if not args.backend_check.parent.is_dir():parser.error('--backend-check report directory must already exist')
        try:
            from control_forge.zcode.zcode_diagnostics import probe_backend
            saved=PickerSettings().load() if args.workspace is None or args.zcode_cli is None else {}
            selected_cli=args.zcode_cli if args.zcode_cli is not None else saved.get('zcodeCli')
            selected_workspace=PickerSettings.choose_workspace(args.workspace,saved.get('workspaceDir'),default_workspace())
            report=probe_backend(commandPath=selected_cli or None,cwd=selected_workspace)
        except Exception as error:
            report={'ok':False,'phase':'probe','message':'后端检测未完成（'+type(error).__name__+'）。',
                    'modelCalled':False,'indexWritten':False,'sessionCreated':False}
        report={'pickerVersion':VERSION,**report}
        try:args.backend_check.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
        except OSError:parser.error('Cannot write --backend-check report')
        raise SystemExit(0 if report.get('ok') is True else 2)
    if args.cdp_task:
        if not args.output:parser.error('--cdp-task requires --output')
        from control_forge.browser.cdp_task import run_task
        result=run_task(args.cdp_task,args.output)
        raise SystemExit(0 if result.get('status')=='completed' else 2)
    if args.package_check:
        import websocket
        report = {'version': VERSION, 'uiMode': 'floating', 'controlPresentation': 'rows', 'fontAwareLayout': True, 'minimumCollapsedWindowSize': [280, 210], 'originalToolbarLayout': True, 'persistentSendFeedback': True, 'contentSendGuard': True, 'chromeWindowActivation': True, 'controlManagement': ['view', 'edit', 'soft-delete', 'reorder', 'declare-sequence'], 'automaticModelCalls': False, 'handoffBackend': 'zcode-native-extension-host', 'requestedPermissionMode': 'yolo', 'permissionScope': 'native-session-request', 'nativePermissionVerified': False, 'zcodeRunnerImported': 'control_forge.zcode.zcode_runner' in sys.modules, 'pickerScriptExists': SCRIPT.is_file(), 'bundledSkillExists': (skill_source() / 'SKILL.md').is_file(), 'iconExists': ICON.is_file(), 'tkVersion': tk.TkVersion, 'websocketVersion': websocket.__version__, 'openedWindow': False, 'connectedBrowser': False}
        report.update(defaultHandoffIntent='learn-and-verify',actionPolicy='infer-from-purpose',manualActionSelection=False,headlessCdpTask=True,
                      learningPlan=learning_task_intent()['learningPlan'],compactLearningInput=True,
                      networkOperations=['observe-network','query-json'],
                      backendSelection='path-cli-first',backendDiagnostic=True,
                      backendSelectionScope='cli-diagnostic-only',
                      nativeBridgeBundled=all((RESOURCE_DIR/'zcode-extension'/name).is_file() for name in ('.claude-plugin/marketplace.json','cdp-picker-bridge/.zcode-plugin/plugin.json','cdp-picker-bridge/package.json','cdp-picker-bridge/extension.js')),
                      desktopBridgeApi=importlib.util.find_spec('control_forge.zcode.desktop_bridge') is not None,
                      persistentSettings=True,modelCatalogSource='zcode-desktop-composer',sessionModelSelection=True,
                      cdpTaskScriptExists=(BROWSER_SCRIPTS/'cdp_task.js').is_file(),
                      learningSkillExists=(RESOURCE_DIR/'skills'/'cdp-learn-and-verify'/'SKILL.md').is_file(),
                      runtimeSkillExists=(RESOURCE_DIR/'skills'/'cdp-browser-runtime'/'SKILL.md').is_file(),
                      runtimeLauncherExists=(RESOURCE_DIR/'skills'/'cdp-browser-runtime'/'scripts'/'run-job.ps1').is_file(),
                      explorationSkillExists=(RESOURCE_DIR/'skills'/'cdp-light-explore'/'SKILL.md').is_file())
        args.package_check.parent.mkdir(parents=True, exist_ok=True)
        args.package_check.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        return
    if os.name == 'nt':
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('CDPControlPicker.Desktop')
        except Exception:
            pass
    root = tk.Tk()
    if not args.smoke_test:
        root.withdraw()
    app = PickerApp(root, args.workspace, args.endpoint)
    if args.zcode_cli is not None:app.zcode_path.set(args.zcode_cli)
    if args.desktop_bridge is not None:app.desktop_bridge_path.set(str(args.desktop_bridge))
    if args.smoke_test:
        root.update_idletasks()
        report = {'version': VERSION, 'uiMode': 'floating', 'windowSize': [root.winfo_width(), root.winfo_height()], 'alwaysOnTop': bool(root.attributes('-topmost')), 'automaticModelCalls': False, 'zcodeRunnerImported': 'control_forge.zcode.zcode_runner' in sys.modules, 'logPath': str(app.log_path()), 'tk': tk.TkVersion, 'pickerScriptExists': SCRIPT.is_file(), 'bundledSkillExists': (skill_source() / 'SKILL.md').is_file(), 'iconExists': ICON.is_file(), 'iconApplied': app.icon_applied, 'connected': bool(app.client), 'captureEnabled': app.capture_enabled}
        args.smoke_test.parent.mkdir(parents=True, exist_ok=True)
        args.smoke_test.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        root.withdraw()
        root.after(50, app.on_close)
    else:
        app.show_capture_orb()
    root.mainloop()


if __name__ == '__main__':
    raise SystemExit(main())
