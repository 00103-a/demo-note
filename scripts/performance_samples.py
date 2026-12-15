"""Deterministic editor workload and process samples shared by measurements."""

import psutil

def sample(host):
    output = []
    for process in [host, *host.children(recursive=True)]:
        try:
            memory = process.memory_full_info()
            cpu = process.cpu_times()
            output.append({'pid': process.pid, 'name': process.name(), 'working_set': memory.rss,
                           'private_commit': memory.private, 'cpu_seconds': cpu.user + cpu.system})
        except psutil.Error:
            pass
    return output


def mixed_document(size):
    def node(kind, text):
        return {"type": kind, "content": [{"type": "text", "text": text}]}

    content = []
    count = 0
    section = 0
    while count < size:
        section += 1
        heading = f"第 {section:03d} 节 · Study note"
        paragraph = "主动回忆时用自己的话解释概念。 Recall the idea and verify it. " * 8
        item = "先写一个中文例子，再补充 one English example."
        code = "function sample(value) {\n  return value + 1;\n}"
        content.extend([
            {**node("heading", heading), "attrs": {"level": 2}},
            node("paragraph", paragraph[:size - count]),
            {"type": "bulletList", "content": [{"type": "listItem", "content": [node("paragraph", item)]}]},
            node("codeBlock", code),
        ])
        count += sum(map(len, [heading, paragraph[:size - count], item, code]))
    return {"type": "doc", "content": content + [{"type": "paragraph"}]}, count

