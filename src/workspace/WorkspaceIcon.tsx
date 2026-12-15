export function WorkspaceIcon({
  kind,
}: {
  kind: "panel" | "file" | "folder" | "close";
}) {
  const paths = {
    panel: "M3 4h14v12H3z M8 4v12",
    file: "M5 3h7l3 3v11H5z M12 3v4h3 M8 10h4 M8 13h4",
    folder: "M2.5 15.5v-10h6l2 2h7v8z",
    close: "M6 6l8 8 M14 6l-8 8",
  };
  return (
    <svg
      aria-hidden="true"
      width="16"
      height="16"
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.45"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d={paths[kind]} />
    </svg>
  );
}
