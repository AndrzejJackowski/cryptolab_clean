(function () {
  const overlay = document.getElementById("proOverlay");
  if (!overlay) return;

  const modal = overlay.querySelector(".il-modal");
  const closeEls = overlay.querySelectorAll('[data-il-close="1"]');

  function closeOverlay() {
    overlay.classList.remove("il-overlay--open");

    // Usuń parametr view (żeby overlay nie wracał po refresh/back)
    const url = new URL(window.location.href);
    url.searchParams.delete("view");
    window.history.replaceState({}, "", url);

    // odblokuj scroll
    document.documentElement.style.overflow = "";
  }

  // premium feel: blokuj scroll tła
  document.documentElement.style.overflow = "hidden";

  // focus na modal (keyboard UX)
  setTimeout(() => { try { modal.focus(); } catch (e) {} }, 0);

  // klik w tło / X / Wróć
  closeEls.forEach(el => el.addEventListener("click", closeOverlay));

  // ESC
  window.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && overlay.classList.contains("il-overlay--open")) {
      closeOverlay();
    }
  });
})();
