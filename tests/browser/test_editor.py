"""V01-05 editor interactions using the actual Tiptap view in Edge."""
import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

from test_browser import vite  # noqa: F401 — reuse the existing Vite fixture

OUT = Path(os.environ.get("AI_NOTES_EDITOR_EVIDENCE", Path(__file__).resolve().parents[2] / "artifacts/v01-05"))
BOX = '[role="textbox"][aria-label="笔记正文"]'

TAURI_FIXTURE = """
window.isTauri = true;
const pending = new Map();
const listeners = new Map();
let lastId = 0;
let sequence = 1;
window.__TAURI_EVENT_PLUGIN_INTERNALS__ = { unregisterListener() {} };
window.__TAURI_INTERNALS__ = {
    transformCallback(fn) { const id = pending.size + 1; pending.set(id, fn); return id; },
    async invoke(cmd, args) {
      if (cmd === 'plugin:event|listen') { const id = ++lastId; listeners.set(id, pending.get(args.handler)); return id; }
      if (cmd === 'plugin:event|unlisten') { listeners.delete(args.eventId); return; }
      if (cmd === 'backend_status') return { phase: 'ready', generation: 1, sequence, message: '测试状态' };
      throw Error('Unexpected IPC: ' + cmd);
    }
};
window.emitPhase = (phase) => {
    const payload = {phase, generation: 1, sequence: ++sequence, message: phase};
    for (const listener of listeners.values()) listener({ payload });
};
"""


@pytest.fixture
def open_editor(vite):
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel=os.environ.get("AI_NOTES_BROWSER", "msedge"),
            args=["--no-proxy-server"],
        )
        context = browser.new_context(
            viewport={"width": 1200, "height": 800},
            permissions=["clipboard-read", "clipboard-write"],
        )

        def open_page(script=None):
            page = context.new_page()
            page.set_default_timeout(6000)
            if script:
                page.add_init_script(script)
            page.goto(vite[0] + "/?editor-fixture=1", wait_until="domcontentloaded")
            expect(page.locator(BOX)).to_have_attribute("contenteditable", "true")
            return page

        yield open_page
        browser.close()


def snapshot(page):
    return page.locator(BOX).evaluate("element => element.editor.getJSON()")


def blank(page):
    page.get_by_role("button", name="编程练习", exact=True).click()
    page.get_by_role("button", name="空白示例", exact=True).click()
    box = page.locator(BOX)
    expect(box).to_be_editable()
    return box


def shot(page, name):
    page.screenshot(path=OUT / f"edge-{name}.png")


def toolbar(page, label):
    return page.get_by_role("group", name="正文格式").get_by_role("button", name=label, exact=True)


def test_ed01_ed04_ed07_format_and_selection(open_editor):
    page = open_editor()
    assert [node["type"] for node in snapshot(page)["content"]] == [
        "paragraph", "heading", "orderedList", "codeBlock", "paragraph",
    ]
    shot(page, "default")
    box = blank(page)
    assert snapshot(page) == {"type": "doc", "content": [{"type": "paragraph"}]}
    shot(page, "empty")
    expect(toolbar(page, "撤销")).to_be_disabled()
    box.click()
    page.keyboard.type("abc")
    page.keyboard.press("Backspace")
    page.keyboard.press("Enter")
    page.keyboard.insert_text("笔记")
    page.wait_for_function(
        """selector => document.querySelector(selector)?.editor.state.doc.lastChild.textContent === "笔记" """,
        arg=BOX,
    )
    page.keyboard.press("Home")
    page.keyboard.press("Shift+End")
    page.wait_for_function(
        "selector => document.querySelector(selector)?.editor.state.selection.empty === false",
        arg=BOX,
    )
    assert box.evaluate("e => e.editor.state.selection.empty") is False
    toolbar(page, "加粗").click()
    expect(box).to_be_focused()
    expect(toolbar(page, "加粗")).to_have_attribute("aria-pressed", "true")
    assert box.evaluate("e => e.editor.state.doc.textBetween(e.editor.state.selection.from, e.editor.state.selection.to)") == "笔记"
    shot(page, "selection-toolbar")
    page.keyboard.press("Control+i")
    expect(toolbar(page, "斜体")).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Control+b")
    expect(toolbar(page, "加粗")).to_have_attribute("aria-pressed", "false")
    page.keyboard.press("Control+b")
    expect(toolbar(page, "加粗")).to_have_attribute("aria-pressed", "true")
    toolbar(page, "删除线").click()
    toolbar(page, "行内代码").click()
    code = snapshot(page)["content"][1]["content"][0]
    assert code["text"] == "笔记" and {"code"} <= {mark["type"] for mark in code["marks"]}
    toolbar(page, "行内代码").click()
    toolbar(page, "加粗").click()
    toolbar(page, "斜体").click()
    toolbar(page, "删除线").click()
    assert {mark["type"] for mark in snapshot(page)["content"][1]["content"][0]["marks"]} == {
        "bold", "italic", "strike"
    }
    for level in [1, 2, 3]:
        toolbar(page, f"{level} 级标题").click()
        expect(toolbar(page, f"{level} 级标题")).to_have_attribute("aria-pressed", "true")
        assert snapshot(page)["content"][1]["attrs"]["level"] == level
    assert snapshot(page)["content"][0]["content"][0]["text"] == "ab"
    shot(page, "rich-text")
    toolbar(page, "3 级标题").click()
    toolbar(page, "无序列表").click()
    assert snapshot(page)["content"][1]["type"] == "bulletList"
    toolbar(page, "有序列表").click()
    assert snapshot(page)["content"][1]["type"] == "orderedList"
    toolbar(page, "有序列表").click()
    toolbar(page, "引用").click()
    assert snapshot(page)["content"][1]["type"] == "blockquote"
    toolbar(page, "引用").click()
    page.keyboard.press("End")
    toolbar(page, "分割线").click()
    assert "horizontalRule" in [node["type"] for node in snapshot(page)["content"]]


def test_ed05_code_indentation_exit_and_overflow(open_editor):
    page = open_editor()
    box = blank(page)
    box.click()
    toolbar(page, "代码块").click()
    expect(toolbar(page, "代码块")).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Tab")
    page.keyboard.type("let x = 1")
    page.keyboard.press("Enter")
    page.keyboard.press("Tab")
    page.keyboard.press("Shift+Tab")
    page.keyboard.insert_text("x".ljust(260, "0"))
    assert snapshot(page)["content"][0]["content"][0]["text"] == "  let x = 1\n" + "x".ljust(260, "0")
    assert box.locator("pre").evaluate("(e) => e.scrollWidth > e.clientWidth")
    assert page.locator("main").evaluate("(e) => e.scrollWidth === e.clientWidth")
    for _ in range(3):
        page.keyboard.press("Enter")
    after_exit = snapshot(page)["content"]
    assert after_exit[0]["content"][0]["text"] == "  let x = 1\n" + "x".ljust(260, "0")
    assert all(node["type"] == "paragraph" for node in after_exit[1:])
    assert box.evaluate("e => e.editor.state.selection.$from.parent.type.name") == "paragraph"
    expect(toolbar(page, "代码块")).to_have_attribute("aria-pressed", "false")
    page.keyboard.press("Tab")
    expect(box).not_to_be_focused()
    page.get_by_role("button", name="主动回忆", exact=True).click()
    expect(box.locator("ol")).to_be_visible()
    shot(page, "list-code")


def test_ed06_ed08_ed10_ed11_ed14_100_switches(open_editor):
    page = open_editor()
    box = page.locator(BOX)

    def append(value):
        box.press("Control+End")
        page.keyboard.press("Enter")
        page.keyboard.insert_text(value)

    a = ("主动回忆", "recall", "A 独立会话")
    b = ("间隔复习", "review", "B 独立会话")
    append(a[2])
    expect(toolbar(page, "撤销")).to_be_enabled()
    initial_a = snapshot(page)
    page.evaluate("window.previousEditor = document.querySelector('.tiptap').editor")
    page.get_by_role("button", name=b[0], exact=True).click()
    expect(toolbar(page, "撤销")).to_be_disabled()
    assert page.evaluate("window.previousEditor !== document.querySelector('.tiptap').editor")
    page.wait_for_function("window.previousEditor.isDestroyed")
    box.press("Control+z")
    assert a[2] not in json.dumps(snapshot(page), ensure_ascii=False)
    append(b[2])
    initial_b = snapshot(page)
    box.press("Control+z")
    assert b[2] not in json.dumps(snapshot(page), ensure_ascii=False)
    box.press("Control+Shift+z")
    assert snapshot(page) == initial_b
    page_errors = []
    page.on("pageerror", lambda error: page_errors.append(str(error)))
    for index in range(100):
        (title, key, content), doc = (a, initial_a) if index % 2 == 0 else (b, initial_b)
        other = b if index % 2 == 0 else a
        page.get_by_role("button", name=title, exact=True).click()
        expect(page.locator("main")).to_have_attribute("data-note-id", key)
        expect(page.get_by_role("button", name=title, exact=True)).to_have_attribute("aria-current", "page")
        expect(box).to_contain_text(content)
        assert other[2] not in box.inner_text()
        assert snapshot(page) == doc
        assert page.locator(".tiptap").count() == 1
    expect(toolbar(page, "撤销")).to_be_disabled()
    page.get_by_role("button", name="关闭当前笔记").click()
    expect(box).to_have_count(0)
    page.get_by_role("button", name=b[0], exact=True).click()
    expect(box).to_contain_text(b[2])
    assert snapshot(page) == initial_b
    assert not page_errors


def test_ed12_composition_simulation(open_editor):
    page = open_editor()
    box = blank(page)
    box.click()
    cdp = page.context.new_cdp_session(page)
    cdp.send("Input.imeSetComposition", {"text": "zhong", "selectionStart": 5, "selectionEnd": 5})
    cdp.send("Input.imeSetComposition", {"text": "# ", "selectionStart": 2, "selectionEnd": 2})
    assert box.evaluate("element => element.editor.state.doc.firstChild.type.name") == "paragraph"
    cdp.send("Input.imeSetComposition", {"text": "中文", "selectionStart": 2, "selectionEnd": 2})
    cdp.send("Input.insertText", {"text": "中文"})
    expect(box).to_have_text("中文")
    assert snapshot(page)["content"][0]["content"] == [{"type": "text", "text": "中文"}]
    page.get_by_role("button", name="主动回忆", exact=True).click()
    page.get_by_role("button", name="空白示例", exact=True).click()
    expect(box).to_have_text("中文")

    box.press("Control+End")
    cdp.send("Input.imeSetComposition", {"text": "候选", "selectionStart": 2, "selectionEnd": 2})
    assert box.evaluate("element => element.editor.view.composing")
    page.get_by_role("button", name="主动回忆", exact=True).click()
    expect(page.locator("main")).to_have_attribute("data-note-id", "recall")
    assert "候选" not in box.inner_text()
    page.get_by_role("button", name="空白示例", exact=True).click()
    expect(box).to_have_text("中文候选")
    assert snapshot(page)["content"][0]["content"] == [{"type": "text", "text": "中文候选"}]


def test_ed13_clipboard_and_schema_filtered_paste(open_editor):
    page = open_editor()
    box = blank(page)
    box.click()
    page.keyboard.type("clipboard")
    page.keyboard.press("Control+a")
    page.keyboard.press("Control+c")
    assert page.evaluate("navigator.clipboard.readText()") == "clipboard"
    page.keyboard.press("Control+x")
    expect(box).to_have_text("")
    page.keyboard.press("Control+v")
    expect(box).to_have_text("clipboard")
    page.keyboard.press("Control+a")
    page.evaluate("""async () => {
        const html = '<p data-custom="outside-schema"><strong>粘贴</strong><u>文字</u></p>';
        await navigator.clipboard.write([new ClipboardItem({'text/html': new Blob([html], {type:'text/html'})})]);
    }""")
    page.keyboard.press("Control+v")
    expect(box).to_have_text("粘贴文字")
    assert snapshot(page)["content"] == [{
        "type": "paragraph", "content": [
            {"type": "text", "marks": [{"type": "bold"}], "text": "粘贴"},
            {"type": "text", "text": "文字"},
        ],
    }]
    assert box.locator("[data-custom], u").count() == 0


def test_ed15_backend_states_preserve_editor(open_editor):
    page = open_editor(TAURI_FIXTURE)
    box = page.locator(BOX)
    box.press("Control+End")
    page.keyboard.press("Enter")
    page.keyboard.insert_text("异常期间保留")
    expected = snapshot(page)
    box.evaluate("e => window.originalEditor = e.editor")
    for phase in ("recovering", "failed", "starting", "stopping"):
        page.evaluate("(phase) => window.emitPhase(phase)", phase)
        expect(page.locator(".status-indicator")).to_have_attribute("data-phase", phase)
        expect(box).to_have_attribute("contenteditable", "false")
        expect(toolbar(page, "加粗")).to_be_disabled()
        box.press("q")
        assert snapshot(page) == expected
        if phase == "failed":
            shot(page, "backend-failed")
    page.evaluate("window.emitPhase('ready')")
    expect(box).to_be_editable()
    assert box.evaluate("e => e.editor === window.originalEditor")
    assert snapshot(page) == expected
    box.press("Control+End")
    page.keyboard.insert_text("继续")
    expect(box).to_contain_text("异常期间保留继续")
# React's development renderer exposes commit fibers to DevTools. Count only
# newly committed fibers marked PerformedWork and check the probe with a toggle.
RENDER_PROBE = """
const wanted = new Set(['App', 'AppLayout', 'Sidebar', 'Workspace', 'NoteEditor', 'EditorToolbar']);
const last = new Map();
window.renderCounts = {};
window.__REACT_DEVTOOLS_GLOBAL_HOOK__ = {
    supportsFiber: true,
    inject() { return 1; },
    onCommitFiberRoot(_, root) {
        const walk = (fiber) => {
            if (!fiber) return;
            const name = fiber.type?.name;
            if (wanted.has(name) && last.get(name) !== fiber) {
                last.set(name, fiber);
                if (fiber.flags & 1) window.renderCounts[name] = (window.renderCounts[name] || 0) + 1;
            }
            walk(fiber.child);
            walk(fiber.sibling);
        };
        walk(root.current);
    },
    onPostCommitFiberRoot() {},
    onCommitFiberUnmount() {},
};
"""


def test_ed16_no_layout_rerender_from_input(open_editor):
    page = open_editor(RENDER_PROBE)
    page.get_by_role("button", name="折叠侧栏").click()
    before = page.evaluate("window.renderCounts")
    assert before["AppLayout"] >= 2
    assert all(component in before for component in ("App", "Sidebar", "Workspace", "NoteEditor", "EditorToolbar"))
    box = page.locator(BOX)
    box.press("Control+End")
    page.keyboard.type("render-check " * 8, delay=5)
    expect(box).to_contain_text("render-check")
    after = page.evaluate("window.renderCounts")
    for component in ("App", "AppLayout", "Sidebar", "Workspace", "NoteEditor"):
        assert after[component] == before[component], (before, after)
    assert after["EditorToolbar"] > before["EditorToolbar"]
    (OUT / "react-render-counts.json").write_text(
        json.dumps({"method": "React development DevTools commit fiber PerformedWork; duplicate alternates ignored",
                    "typed_characters": len("render-check " * 8), "before": before, "after": after}, indent=2),
        encoding="utf-8",
    )
