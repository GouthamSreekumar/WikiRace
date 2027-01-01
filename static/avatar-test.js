(() => {
  "use strict";

  const THEME_STORAGE_KEY = "wikirace_theme";
  function applyTestPageTheme(theme, persist = false) {
    const normalized = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = normalized;
    const isDark = normalized === "dark";
    document.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
      btn.setAttribute("aria-pressed", String(isDark));
      btn.setAttribute(
        "aria-label",
        isDark ? "Switch to white theme" : "Switch to dark theme"
      );
      btn.textContent = isDark ? "White theme" : "Dark theme";
    });
    if (persist) {
      try {
        localStorage.setItem(THEME_STORAGE_KEY, normalized);
      } catch {
        // Ignore storage errors
      }
    }
  }
  let initialTheme = "light";
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY);
    if (saved === "dark" || saved === "light") initialTheme = saved;
  } catch {
    // Ignore storage read errors
  }
  applyTestPageTheme(initialTheme, false);
  document.querySelectorAll("[data-theme-toggle]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      applyTestPageTheme(next, true);
    });
  });

  const av = window.WikiRaceAvatar;
  if (!av) return;

  const summary = document.getElementById("avatar-catalog-summary");
  summary.textContent =
    `${av.HEAD_OPTIONS.length} heads, ${av.EYE_OPTIONS.length} eyes, ${av.EYEBROW_OPTIONS.length - 1} eyebrows (+none), ` +
    `${av.NOSE_OPTIONS.length - 1} noses (+none), ${av.MOUTH_OPTIONS.length} mouths, ${av.HAIR_OPTIONS.length - 1} hairstyles (+none), ` +
    `${av.HAIR_COLOR_OPTIONS.length} hair colours, ${av.EYE_COLOR_OPTIONS.length} eye colours, ` +
    `${av.FACIAL_HAIR_OPTIONS.length - 1} facial hair (+none), ${av.FACE_DETAILS_OPTIONS.length - 1} face details (+none), ` +
    `${av.EYEWEAR_OPTIONS.length - 1} eyewear (+none), ${av.HEADWEAR_OPTIONS.length - 1} headwear (+none), ` +
    `${av.EARRINGS_OPTIONS.length - 1} earrings (+none), ${av.LINE_STYLE_OPTIONS.length} line styles, ` +
    `${av.OUTLINE_COLOR_OPTIONS.length} outline colours, ${av.FACE_COLOR_OPTIONS.length} face colours, ` +
    `${av.BG_COLOR_OPTIONS.length} background colours.`;

  function createPairCard(label, avatar) {
    const card = document.createElement("div");
    card.className = "avatar-test-card";

    const pair = document.createElement("div");
    pair.className = "avatar-size-pair";

    const wrap32 = document.createElement("div");
    wrap32.className = "avatar-frame avatar-frame-32";
    wrap32.appendChild(av.renderAvatarSvg(avatar, 32));

    const wrap128 = document.createElement("div");
    wrap128.className = "avatar-frame avatar-frame-128";
    wrap128.appendChild(av.renderAvatarSvg(avatar, 128));

    pair.appendChild(wrap32);
    pair.appendChild(wrap128);

    const caption = document.createElement("div");
    caption.className = "avatar-test-caption";
    caption.textContent = label;

    const meta = document.createElement("div");
    meta.className = "avatar-test-meta mono";
    meta.textContent = `${avatar.head} / ${avatar.hair} / ${avatar.eyes} / ${avatar.mouth} / ${avatar.eyewear} / ${avatar.headwear}`;

    card.appendChild(pair);
    card.appendChild(caption);
    card.appendChild(meta);
    return card;
  }

  function renderGrids() {
    const darkGrid = document.getElementById("avatar-dark-grid");
    darkGrid.innerHTML = "";
    const darkFaces = [
      { id: "#754524", label: "Chestnut" },
      { id: "#4c2b16", label: "Espresso" },
      { id: "#2d1a10", label: "Deep Umber" },
    ];
    darkFaces.forEach((fc, idx) => {
      const sample = {
        head: av.HEAD_OPTIONS[idx % av.HEAD_OPTIONS.length].id,
        eyes: av.EYE_OPTIONS[(idx + 1) % av.EYE_OPTIONS.length].id,
        eyebrows: av.EYEBROW_OPTIONS[(idx + 1) % av.EYEBROW_OPTIONS.length].id,
        mouth: av.MOUTH_OPTIONS[(idx + 2) % av.MOUTH_OPTIONS.length].id,
        hair: av.HAIR_OPTIONS[(idx + 3) % av.HAIR_OPTIONS.length].id,
        eyewear: av.EYEWEAR_OPTIONS[(idx + 1) % av.EYEWEAR_OPTIONS.length].id,
        headwear: "none",
        earrings: av.EARRINGS_OPTIONS[(idx + 1) % av.EARRINGS_OPTIONS.length].id,
        face_color: fc.id,
        bg_color: av.BG_COLOR_OPTIONS[(idx + 1) % av.BG_COLOR_OPTIONS.length].id,
      };
      darkGrid.appendChild(createPairCard(`${fc.label} (${fc.id})`, sample));
    });

    const hairHeadsGrid = document.getElementById("avatar-hair-heads-grid");
    hairHeadsGrid.innerHTML = "";
    for (const hair of av.HAIR_OPTIONS) {
      for (const head of av.HEAD_OPTIONS) {
        hairHeadsGrid.appendChild(
          createPairCard(`${hair.label} + ${head.label}`, {
            ...av.defaultAvatar(),
            head: head.id,
            hair: hair.id,
          })
        );
      }
    }

    const accHeadsGrid = document.getElementById("avatar-acc-heads-grid");
    accHeadsGrid.innerHTML = "";
    for (const head of av.HEAD_OPTIONS.slice(0, 3)) {
      for (const ew of av.EYEWEAR_OPTIONS) {
        accHeadsGrid.appendChild(
          createPairCard(`Eyewear: ${ew.label} + ${head.label}`, {
            ...av.defaultAvatar(),
            head: head.id,
            eyewear: ew.id,
          })
        );
      }
      for (const hw of av.HEADWEAR_OPTIONS) {
        accHeadsGrid.appendChild(
          createPairCard(`Headwear: ${hw.label} + ${head.label}`, {
            ...av.defaultAvatar(),
            head: head.id,
            headwear: hw.id,
          })
        );
      }
      for (const er of av.EARRINGS_OPTIONS) {
        accHeadsGrid.appendChild(
          createPairCard(`Earrings: ${er.label} + ${head.label}`, {
            ...av.defaultAvatar(),
            head: head.id,
            earrings: er.id,
          })
        );
      }
    }

    const headwearGrid = document.getElementById("avatar-headwear-grid");
    headwearGrid.innerHTML = "";
    for (const head of av.HEAD_OPTIONS.slice(0, 3)) {
      for (const hair of av.HAIR_OPTIONS) {
        for (const hw of ["cap", "headband"]) {
          headwearGrid.appendChild(
            createPairCard(`${head.label} / ${hair.label} + ${hw}`, {
              ...av.defaultAvatar(),
              head: head.id,
              hair: hair.id,
              headwear: hw,
            })
          );
        }
      }
    }

    const comboGrid = document.getElementById("avatar-combo-grid");
    comboGrid.innerHTML = "";
    for (let i = 0; i < 8; i += 1) {
      const sample = {
        head: av.HEAD_OPTIONS[i % av.HEAD_OPTIONS.length].id,
        eyes: av.EYE_OPTIONS[i % av.EYE_OPTIONS.length].id,
        eyebrows: av.EYEBROW_OPTIONS[i % av.EYEBROW_OPTIONS.length].id,
        mouth: av.MOUTH_OPTIONS[i % av.MOUTH_OPTIONS.length].id,
        hair: av.HAIR_OPTIONS[i % av.HAIR_OPTIONS.length].id,
        eyewear: av.EYEWEAR_OPTIONS[i % av.EYEWEAR_OPTIONS.length].id,
        headwear: av.HEADWEAR_OPTIONS[i % av.HEADWEAR_OPTIONS.length].id,
        earrings: av.EARRINGS_OPTIONS[i % av.EARRINGS_OPTIONS.length].id,
        face_details: av.FACE_DETAILS_OPTIONS[i % av.FACE_DETAILS_OPTIONS.length].id,
        face_color: av.FACE_COLOR_OPTIONS[i % av.FACE_COLOR_OPTIONS.length].id,
        bg_color: av.BG_COLOR_OPTIONS[i % av.BG_COLOR_OPTIONS.length].id,
      };
      comboGrid.appendChild(createPairCard(`Preset #${i + 1}`, sample));
    }
    for (let j = 0; j < 4; j += 1) {
      comboGrid.appendChild(createPairCard(`Random #${j + 1}`, av.randomAvatar()));
    }

    const exprGrid = document.getElementById("avatar-expressions-grid");
    if (exprGrid) {
      exprGrid.innerHTML = "";
      for (const eye of av.EYE_OPTIONS) {
        exprGrid.appendChild(
          createPairCard(`Eye: ${eye.label}`, { ...av.defaultAvatar(), eyes: eye.id })
        );
      }
      for (const brow of av.EYEBROW_OPTIONS) {
        exprGrid.appendChild(
          createPairCard(`Brow: ${brow.label}`, { ...av.defaultAvatar(), eyebrows: brow.id })
        );
      }
      for (const nose of av.NOSE_OPTIONS) {
        exprGrid.appendChild(
          createPairCard(`Nose: ${nose.label}`, { ...av.defaultAvatar(), nose: nose.id })
        );
      }
      for (const mouth of av.MOUTH_OPTIONS) {
        exprGrid.appendChild(
          createPairCard(`Mouth: ${mouth.label}`, { ...av.defaultAvatar(), mouth: mouth.id })
        );
      }
    }

    const colorsGrid = document.getElementById("avatar-colors-grid");
    if (colorsGrid) {
      colorsGrid.innerHTML = "";
      const maxLen = Math.max(av.FACE_COLOR_OPTIONS.length, av.BG_COLOR_OPTIONS.length);
      for (let i = 0; i < maxLen; i += 1) {
        const fc = av.FACE_COLOR_OPTIONS[i % av.FACE_COLOR_OPTIONS.length];
        const bg = av.BG_COLOR_OPTIONS[i % av.BG_COLOR_OPTIONS.length];
        colorsGrid.appendChild(
          createPairCard(`${fc.label} / ${bg.label}`, {
            ...av.defaultAvatar(),
            face_color: fc.id,
            bg_color: bg.id,
          })
        );
      }
    }

    const fhGrid = document.getElementById("avatar-facial-hair-grid");
    if (fhGrid) {
      fhGrid.innerHTML = "";
      for (const fh of av.FACIAL_HAIR_OPTIONS) {
        for (const head of av.HEAD_OPTIONS) {
          fhGrid.appendChild(
            createPairCard(`${fh.label} + ${head.label}`, {
              ...av.defaultAvatar(),
              head: head.id,
              facial_hair: fh.id,
            })
          );
        }
      }
      for (const fh of av.FACIAL_HAIR_OPTIONS.filter((o) => o.id !== "none")) {
        for (const mouth of av.MOUTH_OPTIONS) {
          fhGrid.appendChild(
            createPairCard(`${fh.label} + ${mouth.label}`, {
              ...av.defaultAvatar(),
              facial_hair: fh.id,
              mouth: mouth.id,
            })
          );
        }
      }
    }

    const detailsGrid = document.getElementById("avatar-details-grid");
    if (detailsGrid) {
      detailsGrid.innerHTML = "";
      for (const det of av.FACE_DETAILS_OPTIONS) {
        detailsGrid.appendChild(
          createPairCard(`${det.label} (Light)`, {
            ...av.defaultAvatar(),
            face_details: det.id,
            face_color: "#f1c29b",
          })
        );
        detailsGrid.appendChild(
          createPairCard(`${det.label} (Dark)`, {
            ...av.defaultAvatar(),
            face_details: det.id,
            face_color: "#4c2b16",
          })
        );
      }
    }

    const stylesGrid = document.getElementById("avatar-styles-grid");
    if (stylesGrid) {
      stylesGrid.innerHTML = "";
      for (const ls of av.LINE_STYLE_OPTIONS) {
        stylesGrid.appendChild(
          createPairCard(`Line: ${ls.label}`, {
            ...av.defaultAvatar(),
            line_style: ls.id,
          })
        );
      }
      for (const oc of av.OUTLINE_COLOR_OPTIONS) {
        stylesGrid.appendChild(
          createPairCard(`Outline: ${oc.label}`, {
            ...av.defaultAvatar(),
            outline_color: oc.id,
          })
        );
      }
    }
  }

  const filterCategoryEl = document.getElementById("filter-category");
  const filterHeadEl = document.getElementById("filter-head");
  const filterSearchEl = document.getElementById("filter-search");
  const matrixGrid = document.getElementById("avatar-matrix-grid");
  const matrixCountEl = document.getElementById("avatar-matrix-count");

  if (filterCategoryEl) {
    for (const cat of av.CATEGORIES) {
      const optEl = document.createElement("option");
      optEl.value = cat.key;
      optEl.textContent = `${cat.label} (${cat.options.length})`;
      filterCategoryEl.appendChild(optEl);
    }
  }
  if (filterHeadEl) {
    for (const head of av.HEAD_OPTIONS) {
      const optEl = document.createElement("option");
      optEl.value = head.id;
      optEl.textContent = head.label;
      filterHeadEl.appendChild(optEl);
    }
  }

  function renderMatrixGrid() {
    if (!matrixGrid) return;
    matrixGrid.innerHTML = "";
    const catFilter = filterCategoryEl ? filterCategoryEl.value : "all";
    const headFilter = filterHeadEl ? filterHeadEl.value : "all";
    const search = filterSearchEl ? filterSearchEl.value.trim().toLowerCase() : "";

    const targetCategories =
      catFilter === "all"
        ? av.CATEGORIES.filter((c) => c.key !== "head")
        : av.CATEGORIES.filter((c) => c.key === catFilter);
    const targetHeads =
      headFilter === "all"
        ? av.HEAD_OPTIONS
        : av.HEAD_OPTIONS.filter((h) => h.id === headFilter);

    let shown = 0;
    for (const cat of targetCategories) {
      for (const opt of cat.options) {
        if (
          search &&
          !opt.label.toLowerCase().includes(search) &&
          !opt.id.toLowerCase().includes(search) &&
          !cat.label.toLowerCase().includes(search)
        ) {
          continue;
        }
        const headsForCat = cat.key === "head" ? [{ id: opt.id, label: opt.label }] : targetHeads;
        for (const h of headsForCat) {
          const sample = {
            ...av.defaultAvatar(),
            head: h.id,
            [cat.key]: opt.id,
          };
          // Ensure non-default eyes render iris cleanly when testing eye_color
          if (cat.key === "eye_color") {
            sample.eyes = "wide";
          }
          matrixGrid.appendChild(
            createPairCard(`${cat.label}: ${opt.label} × ${h.label}`, sample)
          );
          shown += 1;
        }
      }
    }
    if (matrixCountEl) {
      matrixCountEl.textContent = `Showing ${shown} combinations`;
    }
  }

  renderMatrixGrid();
  renderGrids();
  if (filterCategoryEl) filterCategoryEl.addEventListener("change", renderMatrixGrid);
  if (filterHeadEl) filterHeadEl.addEventListener("change", renderMatrixGrid);
  if (filterSearchEl) filterSearchEl.addEventListener("input", renderMatrixGrid);
  document.getElementById("btn-randomize-grid").addEventListener("click", renderGrids);
})();
