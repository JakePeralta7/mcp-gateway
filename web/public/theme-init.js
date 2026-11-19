(function () {
  var KEY = "mcp-gateway:theme";
  var theme = "system";
  try {
    theme = localStorage.getItem(KEY) || "system";
  } catch (e) {}
  var dark =
    theme === "dark" ||
    (theme === "system" &&
      (window.matchMedia("(prefers-color-scheme: dark)").matches || false));
  document.documentElement.classList.add(dark ? "dark" : "light");
})();
