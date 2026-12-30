try {
  if (localStorage.getItem("ownio.theme") === "porcelain")
    document.documentElement.dataset.theme = "porcelain";
} catch {
  /* Storage can be unavailable in private browsing. */
}
