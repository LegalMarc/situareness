(() => {
  let stored = null;
  try {
    stored = localStorage.getItem("situareness-color-scheme");
  } catch {
    stored = null;
  }
  document
    .querySelector('meta[name="color-scheme"]')
    ?.setAttribute(
      "content",
      stored === "light" || stored === "dark" ? stored : "light dark",
    );
})();
