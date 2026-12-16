"use strict";
const search = document.querySelector("#doc-search");
if (search) {
  const items = Array.from(document.querySelectorAll("[data-doc-search]"));
  const status = document.querySelector("#doc-count");
  const update = () => {
    const terms = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    let remaining = 0;
    for (const item of items) {
      item.hidden = !terms.every(term => item.dataset.docSearch.includes(term));
      if (!item.hidden) remaining++;
    }
    status.textContent = remaining ? remaining + (remaining === 1 ? " result" : " results") : "No matches.";
  };
  search.addEventListener("input", update);
  update();
}
