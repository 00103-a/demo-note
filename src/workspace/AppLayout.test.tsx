import { renderToStaticMarkup } from "react-dom/server";
import { MantineProvider } from "@mantine/core";
import { expect, it } from "vitest";
import { AppLayout } from "./AppLayout";

it("renders the empty collection without a selected note", () => {
  const html = renderToStaticMarkup(
    <MantineProvider>
      <AppLayout folders={[]} statusBar={null} />
    </MantineProvider>,
  );
  expect(html).toContain("暂无示例笔记");
  expect(html).not.toContain("关闭当前笔记");
  expect(html).not.toContain('aria-current="page"');
});
