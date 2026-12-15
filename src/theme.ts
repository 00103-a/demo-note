import { createTheme } from "@mantine/core";

export const theme = createTheme({
  fontFamily: '"Segoe UI", "Microsoft YaHei UI", system-ui, sans-serif',
  fontFamilyMonospace: 'Consolas, "Microsoft YaHei UI", monospace',
  defaultRadius: 4,
  spacing: { xs: "8px", sm: "12px", md: "16px", lg: "24px", xl: "32px" },
  primaryColor: "ink",
  primaryShade: 6,
  colors: {
    ink: [
      "#f7f7f7",
      "#eeeeee",
      "#e8e8e8",
      "#d1d1d1",
      "#a3a3a3",
      "#737373",
      "#262626",
      "#252525",
      "#1d1d1d",
      "#141414",
    ],
  },
});
