"""Isolated full-window verification, also runnable inside the frozen desktop app."""
from __future__ import annotations

import json
import os
import socket
import tempfile
import time
import traceback
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from ai_assistants import AssistantStore, PoolClient, atomic_json
from codex_quota import parse_codex_quota
from ai_assistants_page import AiAssistantsPage, ApiMemberDialog, CodexPresetDialog
from assistant_data import AssistantState, encode_protected

from PySide6.QtCore import QByteArray
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication


def run_ai_assistants_test(app_module) -> int:
    report = {"ok": False}
    window = None
    try:
        qt = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory(prefix="omini-ai-desktop-check-") as directory:
            root = Path(directory)
            patches = [patch.object(app_module, key, root / value) for key, value in {
                "APP_DIR": ".", "SETTINGS_FILE": "settings.json",
            }.items()]
            for item in patches:
                item.start()
            try:
                app_module.save_json(app_module.SETTINGS_FILE, {"theme": "深色"})
                store = AssistantStore(root / "ai-assistants")
                store.data["pool"]["model"] = "fixture-persisted-model"
                store.save(store.data)
                log_dir = root / "ai-assistants" / "history"
                log_dir.mkdir()
                now = datetime.now().astimezone()
                expired = now - timedelta(hours=25)
                expired_line = encode_protected({"time": expired.isoformat(), "event": "fixture",
                                                 "message": "expired-run-log-fixture"})
                (log_dir / f"operations-{expired:%Y-%m}.jsonl").write_bytes(expired_line + b"\n")
                with (log_dir / f"operations-{now:%Y-%m}.jsonl").open("ab") as logs:
                    for index in range(120):
                        logs.write(encode_protected({"time": now.isoformat(), "event": "fixture",
                                                     "message": f"recent-run-log-fixture-{index:03}"}) + b"\n")
                window = app_module.MainWindow()
                window.show()
                window.nav.setCurrentItem(window.nav_items["history"])
                QTest.qWait(60)
                page = window.ai_assistants_page
                view = page.history_view
                bar = view.verticalScrollBar()
                assert bar.maximum() > 0 and bar.value() == bar.maximum()
                assert "recent-run-log-fixture-119" in view.toPlainText()
                assert "expired-run-log-fixture" not in view.toPlainText()
                assert all(expired_line not in path.read_bytes() for path in log_dir.glob("operations-*.jsonl"))
                bar.setValue(0)
                page.report("fixture-new-while-reading", "fixture")
                assert bar.value() == 0
                window.nav.setCurrentItem(window.nav_items["home"])
                window.nav.setCurrentItem(window.nav_items["history"])
                QTest.qWait(60)
                assert bar.value() == bar.maximum()
                page.report("fixture-new-at-bottom", "fixture")
                assert bar.value() == bar.maximum()
                assert not page.codex_store.data["api_profiles"]
                assert not page.codex_store.data["official_profiles"]
                programs = {"codex": page.root / "fixture-Codex.exe",
                            "claude_desktop": page.root / "fixture-Claude.exe",
                            "antigravity": page.root / "fixture-Antigravity.exe"}
                for program in programs.values():
                    program.write_bytes(b"MZfixture")
                with patch("ai_assistants_page.detect_program", side_effect=lambda name, **_: str(programs[name])):
                    page.resume_pool()
                    for name, program in programs.items():
                        window.nav.setCurrentItem(window.nav_items[name])
                        deadline = time.monotonic() + 5
                        while (page.worker or page.profiles[name].program.text() != str(program)) and time.monotonic() < deadline:
                            QTest.qWait(20)
                        assert page.worker is None and page.store.data["profiles"][name]["program"] == str(program)
                window.nav.setCurrentRow(1)
                qt.processEvents()
                assert page.isVisible()
                assert [page.tabs.tabText(index) for index in range(page.tabs.count())] == [
                    "Codex 桌面版", "Antigravity 反重力", "Claude 桌面端", "DeepSeek Harness", "运行日志",
                ]
                assert set(page.profiles) == {"codex", "antigravity", "claude_desktop", "deepseek"}
                assert page.codex_tabs.tabText(0) == "程序启动"
                assert page.codex_tabs.tabText(1) == "API 配置"
                assert page.codex_tabs.tabText(2) == "Token 统计"
                assert page.codex_tabs.tabText(3) == "账号池"
                assert not hasattr(page.profiles["codex"], "kind")
                assert not hasattr(page, "model")
                assert not page.is_running
                selector = page.codex_environment
                assert [selector.itemData(index) for index in range(selector.count())] == ["official", "api", "pool"]
                assert selector.currentData() == "official"
                assert page.profiles["codex"].mode.currentData() == "direct"
                with patch("ai_assistants_page.launch_primary_codex", return_value=None) as primary:
                    page.profiles["codex"].launch_button.click()
                    primary.assert_called_once_with({"program": str(programs["codex"])})
                    primary.reset_mock()
                    main_action = next(action for action in window.tray.contextMenu().actions()
                                       if action.text() == "打开 Codex 主程序")
                    main_action.trigger()
                    primary.assert_called_once_with({"program": str(programs["codex"])})
                saved_api = {"base_url": "https://fixture.example/v1", "model": "fixture-route-model",
                             "api_key": "fixture-route-key"}
                page.codex_tabs.setCurrentWidget(page.codex_api_scroll)
                assert page.codex_empty_label.isVisible()

                def add_named_preset(kind, name):
                    def accept(dialog):
                        dialog.kind.setCurrentIndex(dialog.kind.findData(kind))
                        dialog.name.setText(name)
                        dialog.accept_nonempty()
                        return dialog.result()
                    with patch.object(CodexPresetDialog, "exec", accept):
                        page.codex_add_button.click()
                    return page.codex_store.data[f"selected_{kind}"]

                api_preset = add_named_preset("api", "API 样本")
                assert api_preset and page.codex_api_editor.isVisible() and not page.codex_official_editor.isVisible()
                page.codex_api_url.setText(saved_api["base_url"])
                page.codex_api_key.setText(saved_api["api_key"])
                page.codex_api_model.setText(saved_api["model"])
                page.codex_api_login_button.click()
                official_preset = add_named_preset("official", "官方样本")
                assert official_preset and page.codex_official_editor.isVisible() and not page.codex_api_editor.isVisible()
                api_route = f"codex/api/{api_preset}"
                official_route = f"codex/official/{official_preset}"
                for route in (api_route, official_route):
                    page.codex_store.set_favorite(route, True)
                page.refresh_named_codex_profiles()
                with patch("ai_assistants_page.launch_codex", return_value=1234) as launcher, \
                        patch("ai_assistants_page.launch_primary_codex", return_value=None) as primary:
                    window.tray.contextMenu().aboutToShow.emit()
                    actions = window.tray_favorites_menu.actions()
                    assert len(actions) == 2
                    actions[0].trigger()
                    assert launcher.call_args.kwargs["profile_id"] == api_preset
                    assert launcher.call_args.kwargs["api"] == saved_api
                    actions[1].trigger()
                    primary.assert_called_once_with({"program": str(programs["codex"])})
                assert page.tray_last_launch_option()[0] == official_route
                page.profiles["claude_desktop"].proxy.setText("http://127.0.0.1:7899")
                page.save_profile("claude_desktop")
                assert page.profiles["codex"].proxy.text() == "http://127.0.0.1:7890"
                page.tabs.setCurrentIndex(0)
                page.codex_tabs.setCurrentWidget(page.pool_scroll)
                assert page.codex_tabs.currentWidget() is page.pool_scroll
                assert page.pool_settings.isHidden() and page.pool_member_tools.isHidden()
                assert page.pool_login_controls.isHidden()
                assert page.start_button.isVisible() and page.login_button.isVisible() and page.quota_button.isVisible()
                assert page.stop_button.isHidden()
                assert not hasattr(page, "log")
                assert page.save_session()
                page.pool_proxy.clear()
                with socket.socket() as listener:
                    listener.bind(("127.0.0.1", 0))
                    page.port.setValue(listener.getsockname()[1])
                page.start_pool()
                deadline = time.monotonic() + 20
                while (not page.ready or page.worker) and time.monotonic() < deadline:
                    QTest.qWait(30)
                assert page.ready, page.status.text() + page.history_view.toPlainText()
                assert page.worker is None, "Gateway startup worker has not finished."
                assert page.start_button.isHidden() and page.stop_button.isVisible()
                with patch.object(page.process, "readAllStandardOutput",
                                  return_value=QByteArray(b"fixture gateway diagnostics\n")):
                    page.read_output()
                assert "fixture gateway diagnostics" in page.history_view.toPlainText()
                assert any(record["event"] == "engine" and "fixture gateway diagnostics" in record["message"]
                           for record in page.history.records(include_engine=True))
                client = PoolClient(page.active_pool)
                for index in range(3):
                    credential = root / f'fixture-{index}.json'
                    atomic_json(credential, {"type":"codex", "email":f"member-{index+1}@example.com",
                        "account_id":f"fixture-member-{index}", "access_token":f"fixture-access-{index}",
                        "refresh_token":f"fixture-refresh-{index}", "expired":"2099-01-01T00:00:00Z",
                        "last_refresh":"2099-01-01T00:00:00Z"})
                    client.import_account(credential)
                page.set_accounts(client.accounts()); page.table.selectRow(0)
                assert page.table.columnCount() == 10 and page.strategy.count() == 4
                def fixture_quota(row):
                    index = next(i for i, item in enumerate(page.accounts) if item['name'] == row['name'])
                    return parse_codex_quota({"plan_type":"plus", "rate_limit": {
                        "primary_window":{"used_percent":index*20+10,"limit_window_seconds":18000,"reset_after_seconds":12000},
                        "secondary_window":{"used_percent":index*15+20,"limit_window_seconds":604800,"reset_after_seconds":300000}}})
                with patch.object(PoolClient, 'quota', side_effect=fixture_quota):
                    page.query_quotas(True)
                    deadline = time.monotonic()+10
                    while page.worker and time.monotonic()<deadline: QTest.qWait(20)
                assert page.worker is None and len(page.quotas) == 3
                assert all('剩余' in page.table.item(i, 2).text() for i in range(3))
                page.strategy.setCurrentIndex(page.strategy.findData('balanced'))
                page.apply_schedule()
                deadline = time.monotonic()+10
                while page.worker and time.monotonic()<deadline: QTest.qWait(20)
                assert page.worker is None
                routing = client.request('GET', '/config/routing')
                assert routing['strategy'] == 'round-robin' and not routing['session-affinity']
                api_member = {"label": "API 验证线路", "protocol": "openai", "base_url": "http://127.0.0.1:1/v1",
                    "api_key": "fixture-self-test-key", "proxy": "direct", "headers": {},
                    "models": [{"name": "upstream-fixture", "alias": "api-self-test-model"}], "disabled": False}
                assert page.save_api_member("api-self-test", api_member)
                deadline = time.monotonic() + 10
                while page.worker and time.monotonic() < deadline: QTest.qWait(20)
                assert page.worker is None and page.table.rowCount() == 4
                page.table.selectRow(3)
                assert page.edit_api_button.isEnabled() and page.check_api_button.isEnabled()
                assert not page.quota_button.isEnabled()
                assert any(m['id'] == 'api-self-test-model' for m in client.request('GET', '/models', management=False)['data'])
                runtime = Path(page.runtime.name)
                assert page.login_button.isEnabled()
                page.codex_tabs.setCurrentIndex(0)
                selector.setCurrentIndex(selector.findData("pool"))
                page.codex_pool_model.setText("api-self-test-model")
                program = page.root / "fixture-Codex.exe"
                program.write_bytes(b"MZfixture")
                page.profiles["codex"].program.setText(str(program))
                with patch("ai_assistants_page.launch_codex", return_value=1234) as launcher:
                    page.profiles["codex"].configured_launch_button.click()
                assert launcher.call_args.kwargs["environment"] == "pool"
                assert launcher.call_args.kwargs["pool"]["port"] == page.active_pool["port"]
                assert launcher.call_args.kwargs["pool"]["model"] == "api-self-test-model"
                selector.setCurrentIndex(selector.findData("official"))
                page.codex_tabs.setCurrentWidget(page.pool_scroll)
                with patch.object(app_module.QSystemTrayIcon, "isSystemTrayAvailable", return_value=True), \
                        patch.object(window.tray, "showMessage"):
                    window.close()
                    qt.processEvents()
                    assert not window.isVisible()
                    assert page.is_running
                    window.show()
                page.tabs.setCurrentIndex(1)
                assert page.is_running
                page.tabs.setCurrentIndex(0)
                capture = os.environ.get("OMINI_AI_CAPTURE_DIR")
                if capture:
                    capture_path = Path(capture)
                    capture_path.mkdir(parents=True, exist_ok=True)
                    for dark, name in ((True, "dark"), (False, "light")):
                        if window.dark_theme != dark:
                            window.theme_button.click()
                        QTest.qWait(100)
                        assert window.grab().save(str(capture_path / f"ai-assistants-{name}.png"))
                    page.codex_tabs.setCurrentIndex(0)
                    QTest.qWait(100)
                    assert window.grab().save(str(capture_path / "ai-assistants-profile.png"))
                    page.codex_tabs.setCurrentWidget(page.pool_scroll)
                    window.resize(window.minimumSize())
                    QTest.qWait(100)
                    assert window.grab().save(str(capture_path / "ai-assistants-compact.png"))
                    dialog = ApiMemberDialog(page, api_member)
                    dialog.show(); QTest.qWait(100)
                    assert dialog.grab().save(str(capture_path / "ai-assistants-api-dialog.png"))
                    dialog.close(); dialog.deleteLater()
                page.stop()  # Full app exit preserves the user's last running intent.
                assert not page.is_running
                assert not runtime.exists()
                assert not (page.root / "pool.lock").exists()
                assert (page.root / "settings.json").exists()
                assert AssistantState(page.root).data["service_wanted"]
                restarted = AiAssistantsPage(page.root)
                try:
                    assert restarted.table.rowCount() == 4 and not restarted.is_running
                    assert restarted.accounts[3]["api_member"]
                    assert restarted.store.data["pool"]["api_members"]["api-self-test"]["api_key"] == "fixture-self-test-key"
                    assert all("上次" in restarted.table.item(i, 2).text() for i in range(3))
                    assert restarted.store.data["pool"]["model"] == "fixture-persisted-model"
                    assert restarted.codex_store.data["api_profiles"][api_preset]["model"] == saved_api["model"]
                    assert official_preset in restarted.codex_store.data["official_profiles"]
                    assert {route for route, _ in restarted.tray_launch_options()} == {api_route, official_route}
                    assert restarted.strategy.currentData() == "balanced"
                    assert "额度查询完成" in restarted.history_view.toPlainText()
                    assert "fixture gateway diagnostics" in restarted.history_view.toPlainText()
                    deadline = time.monotonic() + 20
                    while (not restarted.ready or restarted.worker) and time.monotonic() < deadline:
                        QTest.qWait(30)
                    assert restarted.ready, restarted.history_view.toPlainText()
                    restarted.stop_pool()
                    assert not AssistantState(page.root).data["service_wanted"]
                    assert restarted.table.rowCount() == 4
                finally:
                    restarted.stop()
                    if restarted.worker: restarted.worker.wait(15000)
                    restarted.deleteLater(); qt.processEvents()
                stopped = AiAssistantsPage(page.root)
                try:
                    QTest.qWait(700)
                    assert not stopped.is_running and stopped.table.rowCount() == 4
                    assert "手动停止" in stopped.history_view.toPlainText()
                    if capture:
                        stopped.resize(1060, 760)
                        stopped.show(); QTest.qWait(100)
                        assert stopped.grab().save(str(capture_path / "ai-assistants-restored-offline.png"))
                        stopped.tabs.setCurrentIndex(4); QTest.qWait(100)
                        assert stopped.grab().save(str(capture_path / "ai-assistants-history.png"))
                finally:
                    stopped.stop(); stopped.close(); stopped.deleteLater(); qt.processEvents()
                window.quitting = True
                window.close()
                qt.processEvents()
                report = {"ok": True, "version": app_module.APP_VERSION, "tabs": page.tabs.count(),
                          "independent_proxy_profiles": True, "gateway_start_stop": True,
                          "background_tab_switch": True, "tray_background": True, "runtime_cleanup": True,
                          "quota_columns_and_batch_query": True, "live_balanced_scheduling": True,
                          "mixed_api_oauth_members": True, "api_model_registration": True, "api_restart_restore": True,
                          "offline_members_after_restart": True, "persistent_quotas_and_history": True,
                          "resume_running_service": True, "manual_stop_preserved": True}
                report["unified_run_log"] = True
                report["rolling_run_log_and_tail_follow"] = True
                report["codex_launch_environments"] = True
                report["named_presets_and_auto_detection"] = True
            finally:
                if window is not None:
                    window.ai_assistants_page.stop()
                    if window.ai_assistants_page.worker:
                        window.ai_assistants_page.worker.wait(15000)
                    window.quitting = True
                    window.close()
                    window.deleteLater()
                    qt.processEvents()
                for item in reversed(patches):
                    item.stop()
    except Exception as error:
        report["error"] = str(error) or type(error).__name__
        report["traceback"] = traceback.format_exc()
    if os.environ.get("OMINI_SELF_TEST_LOG"):
        target = Path(os.environ["OMINI_SELF_TEST_LOG"])
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=True))
    return 0 if report["ok"] else 1
