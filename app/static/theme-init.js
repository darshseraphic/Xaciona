/* Apply the saved theme before the main stylesheet paints. */
(() => {
  try {
    const savedTheme = localStorage.getItem("xaciona-theme-mode");
    const mode = ["system", "dark", "light"].includes(savedTheme) ? savedTheme : "system";
    document.documentElement.dataset.theme = mode;
    const prefersDark = window.matchMedia?.("(prefers-color-scheme: dark)").matches;
    document.querySelector('meta[name="theme-color"]')?.setAttribute("content", mode === "dark" || (mode === "system" && prefersDark) ? "#171717" : "#ffffff");
  } catch {
    document.documentElement.dataset.theme = "system";
  }
})();
