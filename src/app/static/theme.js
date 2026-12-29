// Runs before the page is drawn, so a chosen theme doesn't flash
try { const saved = localStorage.getItem("theme"); if (saved) document.documentElement.dataset.theme = saved; } catch {}
