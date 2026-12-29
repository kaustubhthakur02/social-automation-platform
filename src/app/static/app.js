// Extras only: every page also works without this file
const root = document.documentElement;
const isDark = () => (root.dataset.theme || (matchMedia("(prefers-color-scheme:dark)").matches ? "dark" : "light")) === "dark";

for (const button of document.querySelectorAll("[data-theme-switch]")) button.addEventListener("click", () => {
  root.dataset.theme = isDark() ? "light" : "dark";
  try { localStorage.setItem("theme", root.dataset.theme); } catch {}
});

// Slow forms say what they are doing, and can't be sent twice
for (const form of document.querySelectorAll("form[data-busy]")) form.addEventListener("submit", () => {
  const button = form.querySelector("button");
  button.disabled = true; button.textContent = form.dataset.busy;
});

for (const button of document.querySelectorAll("[data-copy]")) button.addEventListener("click", async () => {
  const source = document.getElementById(button.dataset.copy), label = button.textContent;
  await navigator.clipboard.writeText(source.value ?? source.textContent);
  button.textContent = "Copied"; setTimeout(() => button.textContent = label, 1500);
});

// On a phone the row of choices is wider than the screen: start at the chosen one
for (const chosen of document.querySelectorAll(".seg > b")) chosen.parentElement.scrollLeft = chosen.offsetLeft - chosen.parentElement.offsetLeft - 24;

// Dots under the slides, and arrows for a mouse
for (const carousel of document.querySelectorAll(".carousel")) {
  const strip = carousel.querySelector(".slides"), count = strip.children.length;
  if (count < 2) continue;
  const dots = document.createElement("div");
  dots.className = "dots"; dots.innerHTML = "<i></i>".repeat(count);
  carousel.after(dots);
  const now = () => Math.round(strip.scrollLeft / strip.clientWidth);
  const arrows = [["before", -1, "Previous slide", "‹"], ["after", 1, "Next slide", "›"]].map(([name, step, label, sign]) => {
    const button = document.createElement("button");
    button.type = "button"; button.className = name; button.ariaLabel = label; button.textContent = sign;
    button.onclick = () => strip.scrollTo({ left: (now() + step) * strip.clientWidth, behavior: "smooth" });
    if (matchMedia("(hover:hover)").matches) carousel.append(button);
    return button;
  });
  const show = () => {
    [...dots.children].forEach((dot, n) => dot.classList.toggle("on", n === now()));
    arrows[0].hidden = now() === 0; arrows[1].hidden = now() === count - 1;
  };
  strip.addEventListener("scroll", show, { passive: true }); show();
}

// The client's usual posting times, to press instead of typing
for (const chips of document.querySelectorAll("[data-times-for]")) {
  const select = document.getElementById(chips.dataset.timesFor), clock = document.getElementById("clock");
  const show = () => {
    const times = (select.selectedOptions[0]?.dataset.times || "").split(",").filter(Boolean);
    chips.hidden = !times.length;
    chips.replaceChildren(...times.map((time) => {
      const button = document.createElement("button");
      button.type = "button"; button.textContent = time; button.onclick = () => { clock.value = time; };
      return button;
    }));
  };
  select.addEventListener("change", show); show();
}
