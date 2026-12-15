/** One timer and at most one automatic check per active library. */
export function startAutosave(check: () => Promise<void>, delay = 5000) {
  let stopped = false;
  let timer: ReturnType<typeof setTimeout>;
  function schedule() {
    if (!stopped) timer = setTimeout(run, delay);
  }
  async function run() {
    try {
      await check();
    } finally {
      schedule();
    }
  }
  schedule();
  return () => {
    stopped = true;
    clearTimeout(timer);
  };
}
