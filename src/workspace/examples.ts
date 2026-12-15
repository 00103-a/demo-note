import type { JSONContent } from "@tiptap/core";
import { emptyDocument } from "../editor/document";

export type Note = { id: string; title: string; document: JSONContent };
export type Folder = { title: string; notes: Note[] };

type Sample = {
  id: string;
  title: string;
  intro: string;
  section: string;
  points: string[];
  code?: string;
  closing: string;
};

const text = (value: string): JSONContent => ({ type: "text", text: value });
const paragraph = (value: string): JSONContent => ({
  type: "paragraph",
  content: [text(value)],
});

function sample({
  id,
  title,
  intro,
  section,
  points,
  code,
  closing,
}: Sample): Note {
  const content: JSONContent[] = [
    paragraph(intro),
    { type: "heading", attrs: { level: 2 }, content: [text(section)] },
    {
      type: "orderedList",
      content: points.map((point) => ({
        type: "listItem",
        content: [paragraph(point)],
      })),
    },
  ];
  if (code) content.push({ type: "codeBlock", content: [text(code)] });
  content.push(paragraph(closing));
  return { id, title, document: { type: "doc", content } };
}

export const examples: Folder[] = [
  {
    title: "学习方法",
    notes: [
      sample({
        id: "recall",
        title: "主动回忆",
        intro:
          "读完一节课，先合上资料，再试着用自己的话写下刚才学到的内容。写不出来的地方，就是下一轮复习的起点。",
        section: "一次三分钟练习",
        points: [
          "写下今天要解释的一个概念。",
          "不看资料，用两三句话回答，再举一个自己的例子。",
          "打开资料核对，只记录漏掉或说错的地方。",
        ],
        code: "问题：什么是主动回忆？\n回答：从记忆里提取信息，再对照资料检查。\n复查：明天先回答一次，再翻开今天的笔记。",
        closing: "下次复习时，先读问题，把回答留到最后看。",
      }),
      sample({
        id: "review",
        title: "间隔复习",
        intro:
          "把同一主题的复习分到不同日子，每次先作答，再决定要不要缩短下一次间隔。",
        section: "安排下一次复习",
        points: [
          "当天记录一个值得回顾的问题。",
          "次日尝试独立作答。",
          "根据答题结果调整复习间隔。",
        ],
        closing: "如果连续两次答不上来，先回到例题找出具体缺口。",
      }),
      sample({
        id: "long-title",
        title: "复习清单：如何把一章课程拆成可独立回答的练习题",
        intro: "每道题只检查一个知识点，答案尽量短，方便日后快速核对。",
        section: "拆分步骤",
        points: [
          "圈出章节中的关键概念。",
          "为每个概念写一个需要解释原因的问题。",
        ],
        closing: "保留最容易答错的题，作为下一次复习的入口。",
      }),
    ],
  },
  {
    title: "课程摘记",
    notes: [
      sample({
        id: "sampling",
        title: "信号与采样",
        intro:
          "采样把连续时间信号变成离散序列。复习时可以先画连续曲线，再在等间隔时刻标出采样点。",
        section: "复习问题",
        points: [
          "采样间隔和采样频率有什么关系？",
          "改变采样间隔后，采样序列会发生什么变化？",
        ],
        closing: "画两组采样点，比较它们分别保留了哪些信息。",
      }),
    ],
  },
  {
    title: "编程练习",
    notes: [
      sample({
        id: "functions",
        title: "函数与输入输出",
        intro:
          "读一个函数时，先记清它接收什么和返回什么，再沿着一个具体值走一遍。",
        section: "检查边界",
        points: ["用一个常见输入走通正常路径。", "检查空输入和临界值。"],
        code: "const double = (value: number) => value * 2;",
        closing: "把预期结果写在调用旁边，方便以后重新核对。",
      }),
      { id: "blank", title: "空白示例", document: emptyDocument() },
    ],
  },
];
