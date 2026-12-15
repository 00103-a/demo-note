"""Play the real workspace against manually released IPC read responses."""

import pytest
from playwright.sync_api import expect, sync_playwright

from test_browser import vite  # noqa: F401


BRIDGE = """
window.isTauri = true;
window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener() {} };
const notes = Object.fromEntries(["A", "B", "C"].map(id => [id, {
  id, title: id, folder_id: null, revision: 7,
  snapshot: {version: 1, document: {type: "doc", content: [
    {type: "paragraph", content: [{type: "text", text: "原稿 " + id}]}
  ]}},
}]));
window.reads = [];
window.writes = [];
let handle = 0;
let firstRead = true;
window.__TAURI_INTERNALS__ = {
  transformCallback: () => ++handle,
  async invoke(command, args) {
    if (command === "backend_status") {
      return {phase: "ready", sequence: 1, generation: 1, message: "就绪"};
    }
    if (command === "plugin:event|listen") return ++handle;
    if (command === "plugin:event|unlisten") return;
    const {op, id, body} = args.operation;
    if (op === "navigation") {
      return {folders: [], notes: Object.values(notes).map(({id, title, folder_id}) =>
        ({id, title, folder_id}))};
    }
    if (op === "save_note") {
      window.writes.push({id, ...body});
      if (body.expected_revision !== notes[id].revision) throw {code: "revision_conflict"};
      notes[id] = {...notes[id], snapshot: body.snapshot, revision: notes[id].revision + 1};
      return notes[id];
    }
    if (op === "read_note") {
      if (firstRead) { firstRead = false; return notes[id]; }
      return new Promise((resolve, reject) => {
        window.reads.push({id, finish: (ok) => {
          if (ok) resolve(notes[id]);
          else reject({code: "note_not_found"});
        }});
      });
    }
    throw new Error(command + "/" + op);
  }
};
"""


@pytest.fixture
def workspace(vite):  # noqa: F811
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True, args=["--no-proxy-server"])
        try:
            page = browser.new_page()
            page.add_init_script(BRIDGE)
            page.goto(vite[0], wait_until="domcontentloaded")
            editor = page.get_by_role("textbox", name="笔记正文")
            expect(editor).to_have_text("原稿 A")
            page.evaluate("window.initialEditor = document.querySelector('.tiptap').editor")
            yield page, editor
        finally:
            browser.close()


def choose(page, name):
    page.get_by_role("button", name=name, exact=True).click()


def started(page, *ids):
    page.wait_for_function(
        "ids => JSON.stringify(window.reads.map(read => read.id)) === JSON.stringify(ids)",
        arg=list(ids),
    )


def finish(page, index, success=True):
    # Drain the Promise chain and allow the browser to commit React's updates
    # before asserting that a stale response had no effect.
    page.evaluate(
        """async ([index, success]) => {
          window.reads[index].finish(success);
          await new Promise(requestAnimationFrame);
          await new Promise(requestAnimationFrame);
        }""",
        [index, success],
    )


def active(page, note_id):
    expect(page.locator("main")).to_have_attribute("data-note-id", note_id)
    expect(page.get_by_role("button", name=note_id, exact=True)).to_have_attribute("aria-current", "page")


def test_late_b_cannot_replace_a_after_return(workspace):
    page, editor = workspace
    choose(page, "B")
    started(page, "B")
    choose(page, "A")
    finish(page, 0)
    assert page.locator("main").get_attribute("data-note-id") == "A"
    assert editor.evaluate("e => e.editor === window.initialEditor")


@pytest.mark.parametrize("success", [True, False], ids=["late-success", "late-failure"])
def test_return_to_active_cancels_pending_read_and_can_save(workspace, success):
    page, editor = workspace
    choose(page, "B")
    started(page, "B")
    expect(editor).to_have_attribute("contenteditable", "false")
    choose(page, "A")
    expect(page.get_by_text("正在读取笔记…")).to_have_count(0, timeout=1500)
    expect(editor).to_have_attribute("contenteditable", "true")
    active(page, "A")
    assert editor.evaluate("e => e.editor === window.initialEditor")
    expect(editor).to_have_text("原稿 A")
    expect(page.locator(".editor-session")).to_contain_text("修订 7")
    expect(page.locator(".editor-session")).to_contain_text("已保存")

    editor.fill("取消读取后继续写")
    finish(page, 0, success)
    active(page, "A")
    assert editor.evaluate("e => e.editor === window.initialEditor")
    expect(editor).to_have_text("取消读取后继续写")
    expect(page.locator(".editor-session")).to_contain_text("未保存")
    expect(page.get_by_role("alert")).to_have_count(0)
    choose(page, "保存笔记")
    expect(page.locator(".editor-session")).to_contain_text("修订 8")
    expect(editor).to_have_text("取消读取后继续写")
    writes = page.evaluate("window.writes")
    assert [(item["id"], item["expected_revision"]) for item in writes] == [("A", 7)]
    assert writes[0]["snapshot"]["document"]["content"][0]["content"][0]["text"] == "取消读取后继续写"


def test_a_b_c_ignores_stale_success_while_c_is_loading(workspace):
    page, editor = workspace
    choose(page, "B")
    started(page, "B")
    choose(page, "C")
    started(page, "B", "C")
    finish(page, 0)
    active(page, "A")
    expect(page.get_by_text("正在读取笔记…")).to_be_visible()
    finish(page, 1)
    active(page, "C")
    expect(editor).to_have_text("原稿 C")
    expect(editor).to_have_attribute("contenteditable", "true")


def test_a_b_c_b_ignores_old_b_and_c_after_latest_b(workspace):
    page, editor = workspace
    for note_id, requests in [("B", ("B",)), ("C", ("B", "C")), ("B", ("B", "C", "B"))]:
        choose(page, note_id)
        started(page, *requests)
    finish(page, 2)
    active(page, "B")
    editor.fill("最终 B 的新正文")
    finish(page, 1)
    finish(page, 0, False)
    active(page, "B")
    expect(editor).to_have_text("最终 B 的新正文")
    expect(page.locator(".editor-session")).to_contain_text("未保存")
    expect(page.get_by_role("alert")).to_have_count(0)


@pytest.mark.parametrize("action", ["保存", "放弃", "取消"], ids=["save", "discard", "cancel"])
def test_dirty_leave_actions(workspace, action):
    page, editor = workspace
    editor.fill("A 尚未保存")
    choose(page, "B")
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text("当前笔记尚有未保存的修改")
    assert page.evaluate("window.reads.length") == 0
    dialog.get_by_role("button", name=action, exact=True).click()
    if action == "取消":
        expect(editor).to_have_attribute("contenteditable", "true")
        active(page, "A")
        expect(editor).to_have_text("A 尚未保存")
        expect(page.locator(".editor-session")).to_contain_text("未保存")
        assert page.evaluate("window.reads.length") == 0
    else:
        started(page, "B")
        finish(page, 0)
        active(page, "B")
        choose(page, "A")
        started(page, "B", "A")
        finish(page, 1)
        active(page, "A")
        expect(editor).to_have_text("A 尚未保存" if action == "保存" else "原稿 A")
        expect(page.locator(".editor-session")).to_contain_text("修订 8" if action == "保存" else "修订 7")
    assert page.evaluate("window.writes.length") == int(action == "保存")


def test_cancel_second_leave_during_pending_read_keeps_dirty_editor(workspace):
    page, editor = workspace
    editor.fill("保留本地稿")
    choose(page, "B")
    page.get_by_role("dialog").get_by_role("button", name="放弃", exact=True).click()
    started(page, "B")
    choose(page, "C")
    page.get_by_role("dialog").get_by_role("button", name="取消", exact=True).click()
    finish(page, 0)
    active(page, "A")
    expect(editor).to_have_attribute("contenteditable", "true", timeout=1500)
    expect(page.get_by_text("正在读取笔记…")).to_have_count(0)
    expect(editor).to_have_text("保留本地稿")
    expect(page.locator(".editor-session")).to_contain_text("未保存")
    assert editor.evaluate("e => e.editor === window.initialEditor")
    assert page.evaluate("window.writes.length") == 0
