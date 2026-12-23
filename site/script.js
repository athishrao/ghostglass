const template = document.getElementById("screen");
document.querySelectorAll(".screen").forEach(el => el.append(template.content.cloneNode(true)));

const stage = document.querySelector(".stage");
const slider = document.getElementById("slider");
const show = x => { stage.style.setProperty("--x", x + "%"); slider.value = x; };

// Sweep the glass back and forth until the visitor takes over.
let auto = !matchMedia("(prefers-reduced-motion: reduce)").matches;
const tick = t => {
  if (!auto) return;
  show(50 + 46 * Math.sin(t / 1600));
  requestAnimationFrame(tick);
};
requestAnimationFrame(tick);
slider.addEventListener("input", () => { auto = false; show(slider.value); });

const copy = document.getElementById("copy");
copy.addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(document.getElementById("cmd").textContent);
    copy.textContent = "Copied";
  } catch {
    copy.textContent = "Select and copy";
  }
});
