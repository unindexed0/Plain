"use strict";
const input = document.querySelector("#search");
const cards = [...document.querySelectorAll("[data-package]")];
const status = document.querySelector("#results");
function search() {
  const terms = input.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
  let count = 0;
  for (const card of cards) {
    const text = card.dataset.search;
    card.hidden = !terms.every(term => text.includes(term));
    if (!card.hidden) count++;
  }
  status.textContent = count ? count + (count === 1 ? " package" : " packages") : "No packages match.";
}
input.addEventListener("input", search);
search();
