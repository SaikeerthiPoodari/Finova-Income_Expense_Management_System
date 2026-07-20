(function () {
  const menuButton = document.getElementById("menuButton");
  const sidebarPanel = document.getElementById("sidebarPanel");
  const sidebarOverlay = document.getElementById("sidebarOverlay");
  const darkModeToggle = document.getElementById("darkModeToggle");
  const skeleton = document.getElementById("appSkeleton");

  function closeSidebar() {
    if (!sidebarPanel) return;
    sidebarPanel.classList.add("-translate-x-full");
    if (sidebarOverlay) sidebarOverlay.classList.add("hidden");
  }

  function openSidebar() {
    if (!sidebarPanel) return;
    sidebarPanel.classList.remove("-translate-x-full");
    if (sidebarOverlay) sidebarOverlay.classList.remove("hidden");
  }

  if (menuButton && sidebarPanel) {
    menuButton.addEventListener("click", function () {
      if (sidebarPanel.classList.contains("-translate-x-full")) {
        openSidebar();
      } else {
        closeSidebar();
      }
    });
  }

  if (sidebarOverlay) {
    sidebarOverlay.addEventListener("click", closeSidebar);
  }

  if (darkModeToggle) {
    darkModeToggle.addEventListener("click", function () {
      const root = document.documentElement;
      root.classList.toggle("dark");
      localStorage.setItem("theme", root.classList.contains("dark") ? "dark" : "light");
    });
  }

  document.querySelectorAll("[data-bank-picker]").forEach(function (picker) {
    const inputId = picker.getAttribute("data-input-id");
    const input = inputId ? document.getElementById(inputId) : null;
    const bankList = picker.querySelector("[data-bank-list]");
    const emptyState = picker.querySelector("[data-bank-empty]");
    const options = Array.from(picker.querySelectorAll("[data-bank-option]"));
    if (!input || options.length === 0 || !bankList) return;

    function normalize(value) {
      return (value || "").toLowerCase().replace(/[^a-z0-9]/g, "");
    }

    function applyFilter() {
      const term = (input.value || "").toLowerCase().trim();
      const normTerm = normalize(term);
      let visibleCount = 0;
      options.forEach(function (option) {
        const searchable = (option.getAttribute("data-bank-search") || option.getAttribute("data-bank-value") || "").toLowerCase();
        const normSearch = normalize(searchable);
        const isVisible = !term || searchable.includes(term) || normSearch.includes(normTerm);
        option.style.display = isVisible ? "" : "none";
        if (isVisible) visibleCount += 1;
      });
      if (emptyState) {
        emptyState.classList.toggle("hidden", visibleCount > 0);
      }
      return visibleCount;
    }

    options.forEach(function (option) {
      option.addEventListener("mousedown", function (event) {
        event.preventDefault();
      });
      option.addEventListener("click", function () {
        const value = option.getAttribute("data-bank-value") || "";
        input.value = value;
        applyFilter();
        input.focus();
      });
    });

    input.addEventListener("focus", applyFilter);
    input.addEventListener("input", applyFilter);
    input.addEventListener("keydown", function (event) {
      if (event.key !== "Enter") return;
      const firstVisible = options.find(function (option) {
        return option.style.display !== "none";
      });
      if (firstVisible) {
        event.preventDefault();
        input.value = firstVisible.getAttribute("data-bank-value") || "";
        applyFilter();
      }
    });

    applyFilter();
  });

  document.querySelectorAll("[data-toast-close]").forEach(function (button) {
    button.addEventListener("click", function () {
      const toast = button.closest(".toast-item");
      if (toast) toast.remove();
    });
  });

  setTimeout(function () {
    document.querySelectorAll(".toast-item").forEach(function (toast) {
      toast.classList.add("opacity-0", "translate-x-2");
      setTimeout(function () {
        toast.remove();
      }, 250);
    });
  }, 3200);

  window.addEventListener("load", function () {
    if (!skeleton) return;
    skeleton.classList.add("opacity-0");
    setTimeout(function () {
      skeleton.remove();
    }, 250);
  });
})();
