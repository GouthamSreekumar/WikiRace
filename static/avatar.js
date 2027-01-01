(() => {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";
  const schema = window.WikiRaceAvatarOptions;
  if (!schema || !Array.isArray(schema.categories) || !schema.defaults) {
    throw new Error("WikiRaceAvatarOptions must be loaded before avatar.js");
  }

  const CATEGORIES = schema.categories;
  const DEFAULTS = { ...schema.defaults };
  const CATALOG = Object.fromEntries(CATEGORIES.map((cat) => [cat.key, cat.options]));
  const OPTION_MAPS = Object.fromEntries(
    CATEGORIES.map((cat) => [cat.key, Object.fromEntries(cat.options.map((opt) => [opt.id, opt]))])
  );
  const VALID_SETS = Object.fromEntries(
    CATEGORIES.map((cat) => [cat.key, new Set(cat.options.map((opt) => opt.id))])
  );

  let clipCounter = 0;

  const DOODLE_BASE_HEX = {
    grid: "#fefce8",
    paper: "#f1f5f9",
    stars: "#1e1b4b",
    sparkles: "#fdf2f8",
    speed: "#fef9c3",
  };

  function contrastRatio(lumA, lumB) {
    const hi = Math.max(lumA, lumB);
    const lo = Math.min(lumA, lumB);
    return (hi + 0.05) / (lo + 0.05);
  }

  function optionHexStops(categoryKey, optionId, fallbackHex) {
    const opt = OPTION_MAPS[categoryKey] ? OPTION_MAPS[categoryKey][optionId] : null;
    if (opt && Array.isArray(opt.stops) && opt.stops.length >= 2) {
      return opt.stops;
    }
    if (opt && Array.isArray(opt.gradient) && opt.gradient.length >= 2) {
      return opt.gradient;
    }
    if (opt && opt.doodle && DOODLE_BASE_HEX[opt.doodle]) {
      return [DOODLE_BASE_HEX[opt.doodle]];
    }
    if (categoryKey === "bg_color" && optionId === "transparent") {
      return ["#ffffff"];
    }
    if (typeof optionId === "string" && /^#[0-9a-fA-F]{6}$/.test(optionId)) {
      return [optionId];
    }
    return [fallbackHex];
  }

  function isHighContrastAvatar(rawAvatar) {
    const av = normalizeAvatar(rawAvatar);
    const faceLum = hexRelativeLuminance(av.face_color);
    const bgLums = optionHexStops("bg_color", av.bg_color, DEFAULTS.bg_color).map(hexRelativeLuminance);
    for (const bgLum of bgLums) {
      const ratio = contrastRatio(faceLum, bgLum);
      if (faceLum < 0.22 || bgLum < 0.22) {
        if (ratio < 2.15) return false;
      } else if (ratio < 1.15) {
        return false;
      }
    }

    const inkHex = resolveOutlineInk(av.face_color, av.outline_color);
    const inkLum = hexRelativeLuminance(inkHex);
    if (contrastRatio(inkLum, faceLum) < 3.0) {
      return false;
    }

    const hairLums = optionHexStops("hair_color", av.hair_color, DEFAULTS.hair_color).map(
      hexRelativeLuminance
    );
    if (av.hair !== "none" && av.hair !== "bald_shine") {
      for (const hLum of hairLums) {
        if (contrastRatio(hLum, faceLum) < 1.35) return false;
        for (const bgLum of bgLums) {
          if ((hLum < 0.18 || bgLum < 0.18) && contrastRatio(hLum, bgLum) < 1.55) {
            return false;
          }
          if (hLum > 0.82 && bgLum > 0.82 && contrastRatio(hLum, bgLum) < 1.18) {
            return false;
          }
        }
      }
    }
    if (av.facial_hair !== "none") {
      for (const hLum of hairLums) {
        if (contrastRatio(hLum, faceLum) < 1.45) return false;
      }
    }
    return true;
  }

  function pickRandom(items) {
    return items[Math.floor(Math.random() * items.length)].id;
  }

  function randomAvatar() {
    for (let attempt = 0; attempt < 60; attempt += 1) {
      const out = {};
      for (const cat of CATEGORIES) {
        out[cat.key] = pickRandom(cat.options);
      }
      if (isHighContrastAvatar(out)) {
        return out;
      }
    }

    const fallback = {};
    for (const cat of CATEGORIES) {
      fallback[cat.key] = pickRandom(cat.options);
    }
    fallback.outline_color = "auto";
    const goodBgs = (CATALOG.bg_color || []).filter((opt) =>
      isHighContrastAvatar({ ...fallback, bg_color: opt.id })
    );
    if (goodBgs.length) {
      fallback.bg_color = pickRandom(goodBgs);
    }
    const goodHairColors = (CATALOG.hair_color || []).filter((opt) =>
      isHighContrastAvatar({ ...fallback, hair_color: opt.id })
    );
    if (goodHairColors.length) {
      fallback.hair_color = pickRandom(goodHairColors);
    } else {
      fallback.bg_color = DEFAULTS.bg_color;
      fallback.hair_color = DEFAULTS.hair_color;
    }
    return fallback;
  }

  function defaultAvatar() {
    return { ...DEFAULTS };
  }

  const LEGACY_ACCESSORY_MAP = {
    none: null,
    round_glasses: ["eyewear", "round_glasses"],
    sunglasses: ["eyewear", "sunglasses"],
    headband: ["headwear", "headband"],
    cap: ["headwear", "cap"],
    blush: ["face_details", "blush"],
    earrings: ["earrings", "hoops"],
  };

  function normalizeAvatar(raw) {
    const out = {};
    const obj = raw && typeof raw === "object" && !Array.isArray(raw) ? raw : {};
    for (const cat of CATEGORIES) {
      const val = obj[cat.key];
      out[cat.key] =
        typeof val === "string" && VALID_SETS[cat.key].has(val)
          ? val
          : DEFAULTS[cat.key];
    }
    if (typeof obj.accessory === "string" && Object.prototype.hasOwnProperty.call(LEGACY_ACCESSORY_MAP, obj.accessory)) {
      const mapped = LEGACY_ACCESSORY_MAP[obj.accessory];
      if (mapped && (!(mapped[0] in obj) || obj[mapped[0]] === DEFAULTS[mapped[0]])) {
        out[mapped[0]] = mapped[1];
      }
    }
    return out;
  }

  function hexRelativeLuminance(hex) {
    if (typeof hex !== "string" || !/^#[0-9a-fA-F]{6}$/.test(hex)) {
      return 0.5;
    }
    const r8 = parseInt(hex.slice(1, 3), 16) / 255;
    const g8 = parseInt(hex.slice(3, 5), 16) / 255;
    const b8 = parseInt(hex.slice(5, 7), 16) / 255;
    const toLinear = (c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
    return 0.2126 * toLinear(r8) + 0.7152 * toLinear(g8) + 0.0722 * toLinear(b8);
  }

  function lineInkForFace(faceHex) {
    return hexRelativeLuminance(faceHex) < 0.16 ? "#f4efe6" : "#1f2328";
  }

  function resolveOutlineInk(faceHex, outlineColorId = DEFAULTS.outline_color) {
    if (outlineColorId === "inverted") {
      return hexRelativeLuminance(faceHex) < 0.16 ? "#111827" : "#f4efe6";
    }
    if (typeof outlineColorId === "string" && /^#[0-9a-fA-F]{6}$/.test(outlineColorId)) {
      return outlineColorId;
    }
    return lineInkForFace(faceHex);
  }

  function hairStyleForFace(
    faceHex,
    hairColorId = DEFAULTS.hair_color,
    defsEl = null,
    gradId = "",
    outlineColorId = DEFAULTS.outline_color
  ) {
    const faceLum = hexRelativeLuminance(faceHex);
    const hasCustomOutline = Boolean(outlineColorId && outlineColorId !== "auto");
    const customInk = hasCustomOutline ? resolveOutlineInk(faceHex, outlineColorId) : null;
    const opt = OPTION_MAPS.hair_color ? OPTION_MAPS.hair_color[hairColorId] : null;
    if (opt && Array.isArray(opt.stops) && opt.stops.length >= 2) {
      let fillRef = opt.stops[0];
      if (defsEl && gradId) {
        const isSplit = opt.mode === "split";
        const lg = svgEl("linearGradient", {
          id: gradId,
          x1: "0%",
          y1: "0%",
          x2: isSplit ? "100%" : "0%",
          y2: isSplit ? "0%" : "100%",
        });
        if (isSplit) {
          lg.appendChild(svgEl("stop", { offset: "0%", "stop-color": opt.stops[0] }));
          lg.appendChild(svgEl("stop", { offset: "50%", "stop-color": opt.stops[0] }));
          lg.appendChild(svgEl("stop", { offset: "50%", "stop-color": opt.stops[1] }));
          lg.appendChild(svgEl("stop", { offset: "100%", "stop-color": opt.stops[1] }));
        } else {
          lg.appendChild(svgEl("stop", { offset: "0%", "stop-color": opt.stops[0] }));
          lg.appendChild(svgEl("stop", { offset: "100%", "stop-color": opt.stops[1] }));
        }
        defsEl.appendChild(lg);
        fillRef = `url(#${gradId})`;
      }
      const minLum = Math.min(hexRelativeLuminance(opt.stops[0]), hexRelativeLuminance(opt.stops[1]));
      if (!hasCustomOutline && faceLum < 0.16 && minLum < 0.08) {
        return {
          fill: fillRef,
          stroke: "rgba(244, 239, 230, 0.45)",
          strokeWidth: 1.7,
        };
      }
      return {
        fill: fillRef,
        stroke: customInk || (faceLum < 0.16 ? "#f4efe6" : "#1f2328"),
        strokeWidth: 2.3,
      };
    }

    const chosenHair =
      typeof hairColorId === "string" && /^#[0-9a-fA-F]{6}$/.test(hairColorId)
        ? hairColorId
        : DEFAULTS.hair_color;
    const hairLum = hexRelativeLuminance(chosenHair);
    if (!hasCustomOutline && faceLum < 0.16 && hairLum < 0.08) {
      return {
        fill: chosenHair === "#2a262c" ? "#161419" : chosenHair,
        stroke: "rgba(244, 239, 230, 0.42)",
        strokeWidth: 1.6,
      };
    }
    return {
      fill: chosenHair,
      stroke: customInk || (faceLum < 0.16 ? "#f4efe6" : "#1f2328"),
      strokeWidth: 2.3,
    };
  }

  function renderBackdropLayer(clippedGroup, bgId, defsEl, gradId, opts = null) {
    if (bgId === "transparent") {
      if (opts && opts.checkerTransparent) {
        for (let r = 0; r < 10; r += 1) {
          for (let col = 0; col < 10; col += 1) {
            clippedGroup.appendChild(
              svgEl("rect", {
                x: col * 10,
                y: r * 10,
                width: 10,
                height: 10,
                fill: (r + col) % 2 === 0 ? "#ffffff" : "#cbd5e1",
                "data-part": "backdrop-checker",
              })
            );
          }
        }
      }
      return;
    }
    const opt = OPTION_MAPS.bg_color ? OPTION_MAPS.bg_color[bgId] : null;
    if (opt && opt.doodle) {
      if (opt.doodle === "grid") {
        clippedGroup.appendChild(
          svgEl("rect", { x: 0, y: 0, width: 100, height: 100, fill: "#fefce8", "data-part": "backdrop" })
        );
        for (let pos = 12; pos < 100; pos += 12) {
          clippedGroup.appendChild(
            svgEl("path", {
              d: `M${pos} 0 L${pos} 100 M0 ${pos} L100 ${pos}`,
              stroke: "#93c5fd",
              "stroke-width": 1.1,
              "data-part": "backdrop-doodle",
            })
          );
        }
        clippedGroup.appendChild(
          svgEl("path", { d: "M18 0 L18 100", stroke: "#fca5a5", "stroke-width": 1.6, "data-part": "backdrop-doodle" })
        );
        return;
      }
      if (opt.doodle === "paper") {
        clippedGroup.appendChild(
          svgEl("rect", { x: 0, y: 0, width: 100, height: 100, fill: "#f1f5f9", "data-part": "backdrop" })
        );
        for (const [pts, shade] of [
          ["0,0 52,0 32,34 0,28", "#e2e8f0"],
          ["52,0 100,0 100,32 68,26", "#cbd5e1"],
          ["0,64 28,74 16,100 0,100", "#cbd5e1"],
          ["72,66 100,56 100,100 66,100", "#e2e8f0"],
        ]) {
          clippedGroup.appendChild(svgEl("polygon", { points: pts, fill: shade, "data-part": "backdrop-doodle" }));
        }
        clippedGroup.appendChild(
          svgEl("path", {
            d: "M0 28 L32 34 L52 0 M32 34 L68 26 L100 32 M0 64 L28 74 L16 100 M72 66 L100 56",
            fill: "none",
            stroke: "#94a3b8",
            "stroke-width": 1.2,
            "data-part": "backdrop-doodle",
          })
        );
        return;
      }
      if (opt.doodle === "stars") {
        clippedGroup.appendChild(
          svgEl("rect", { x: 0, y: 0, width: 100, height: 100, fill: "#1e1b4b", "data-part": "backdrop" })
        );
        for (const [sx, sy, r, col] of [
          [16, 18, 5, "#fde047"],
          [84, 18, 4.5, "#38bdf8"],
          [11, 50, 4.2, "#38bdf8"],
          [89, 50, 5, "#fde047"],
          [18, 84, 4.8, "#fde047"],
          [82, 84, 4.2, "#f472b6"],
        ]) {
          clippedGroup.appendChild(
            svgEl("path", {
              d: `M${sx} ${sy - r} L${sx + r * 0.35} ${sy - r * 0.35} L${sx + r} ${sy} L${sx + r * 0.35} ${sy + r * 0.35} L${sx} ${sy + r} L${sx - r * 0.35} ${sy + r * 0.35} L${sx - r} ${sy} L${sx - r * 0.35} ${sy - r * 0.35} Z`,
              fill: col,
              "data-part": "backdrop-doodle",
            })
          );
        }
        return;
      }
      if (opt.doodle === "sparkles") {
        clippedGroup.appendChild(
          svgEl("rect", { x: 0, y: 0, width: 100, height: 100, fill: "#fdf2f8", "data-part": "backdrop" })
        );
        for (const [sx, sy, s, col] of [
          [15, 22, 6, "#ec4899"],
          [85, 20, 5.5, "#f59e0b"],
          [12, 74, 5, "#8b5cf6"],
          [86, 76, 6, "#ec4899"],
        ]) {
          clippedGroup.appendChild(
            svgEl("path", {
              d: `M${sx} ${sy - s} Q${sx} ${sy} ${sx + s} ${sy} Q${sx} ${sy} ${sx} ${sy + s} Q${sx} ${sy} ${sx - s} ${sy} Q${sx} ${sy} ${sx} ${sy - s} Z`,
              fill: col,
              "data-part": "backdrop-doodle",
            })
          );
        }
        for (const [dx, dy] of [
          [26, 12],
          [74, 11],
          [91, 46],
          [9, 46],
        ]) {
          clippedGroup.appendChild(svgEl("circle", { cx: dx, cy: dy, r: 2.0, fill: "#f59e0b", "data-part": "backdrop-doodle" }));
        }
        return;
      }
      if (opt.doodle === "speed") {
        clippedGroup.appendChild(
          svgEl("rect", { x: 0, y: 0, width: 100, height: 100, fill: "#fef9c3", "data-part": "backdrop" })
        );
        for (let i = 0; i < 16; i += 1) {
          const ang = (i * Math.PI * 2) / 16;
          const x1 = +(50 + Math.cos(ang) * 32).toFixed(2);
          const y1 = +(50 + Math.sin(ang) * 32).toFixed(2);
          const x2 = +(50 + Math.cos(ang - 0.05) * 52).toFixed(2);
          const y2 = +(50 + Math.sin(ang - 0.05) * 52).toFixed(2);
          const x3 = +(50 + Math.cos(ang + 0.05) * 52).toFixed(2);
          const y3 = +(50 + Math.sin(ang + 0.05) * 52).toFixed(2);
          clippedGroup.appendChild(
            svgEl("polygon", {
              points: `${x1},${y1} ${x2},${y2} ${x3},${y3}`,
              fill: "#1d4ed8",
              opacity: "0.75",
              "data-part": "backdrop-doodle",
            })
          );
        }
        return;
      }
    }

    const bgFill = resolveBackgroundFill(bgId, defsEl, gradId);
    if (bgFill !== null) {
      clippedGroup.appendChild(
        svgEl("circle", { cx: 50, cy: 50, r: 50, fill: bgFill, "data-part": "backdrop" })
      );
    }
  }

  function applyOutlineAndLineStyle(clippedGroup, outlineColorId, ink, lineStyle) {
    const customOutline = Boolean(outlineColorId && outlineColorId !== "auto");
    const stroked = Array.from(clippedGroup.querySelectorAll("[stroke]")).filter((el) => {
      const dp = el.getAttribute("data-part");
      return dp !== "backdrop" && dp !== "backdrop-doodle";
    });

    if (customOutline) {
      for (const el of stroked) {
        const s = el.getAttribute("stroke");
        if (s === "#1f2328" || s === "#172554") {
          el.setAttribute("stroke", ink);
        }
      }
    }

    if (lineStyle === "marker") {
      for (const el of stroked) {
        const w = parseFloat(el.getAttribute("stroke-width") || "2");
        el.setAttribute("stroke-width", String(+Math.min(6.5, Math.max(2.2, w * 1.45)).toFixed(2)));
        el.setAttribute("stroke-linecap", "round");
        el.setAttribute("stroke-linejoin", "round");
      }
    } else if (lineStyle === "dotted") {
      for (const el of stroked) {
        el.setAttribute("stroke-dasharray", "1.6 4.4");
        el.setAttribute("stroke-linecap", "round");
      }
    } else if (lineStyle === "sketchy") {
      const toClone = stroked.slice(0, 12);
      for (const el of stroked) {
        el.setAttribute("stroke-dasharray", "8 1.8 4 1.8");
        el.setAttribute("stroke-linecap", "round");
      }
      for (const el of toClone) {
        const clone = el.cloneNode(false);
        clone.setAttribute("fill", "none");
        clone.setAttribute("stroke-width", "1.2");
        clone.setAttribute("opacity", "0.52");
        clone.setAttribute("data-part", "sketch-line");
        const existingTx = clone.getAttribute("transform") || "";
        clone.setAttribute("transform", `${existingTx} translate(1.1 -0.8)`.trim());
        clippedGroup.appendChild(clone);
      }
    }
  }

  function resolveBackgroundFill(bgId, defsEl, gradId) {
    if (bgId === "transparent") return null;
    const opt = OPTION_MAPS.bg_color ? OPTION_MAPS.bg_color[bgId] : null;
    if (opt && Array.isArray(opt.gradient) && opt.gradient.length >= 2) {
      const lg = svgEl("linearGradient", {
        id: gradId,
        x1: "0%",
        y1: "0%",
        x2: "100%",
        y2: "100%",
      });
      lg.appendChild(svgEl("stop", { offset: "0%", "stop-color": opt.gradient[0] }));
      lg.appendChild(svgEl("stop", { offset: "100%", "stop-color": opt.gradient[1] }));
      defsEl.appendChild(lg);
      return `url(#${gradId})`;
    }
    return typeof bgId === "string" && /^#[0-9a-fA-F]{6}$/.test(bgId)
      ? bgId
      : DEFAULTS.bg_color;
  }

  function eyeFillStyle(eyeColorHex, faceHex, ink) {
    const chosenEye =
      typeof eyeColorHex === "string" && /^#[0-9a-fA-F]{6}$/.test(eyeColorHex)
        ? eyeColorHex
        : DEFAULTS.eye_color;
    const lumDiff = Math.abs(hexRelativeLuminance(chosenEye) - hexRelativeLuminance(faceHex));
    const needsBorder = chosenEye !== "#1b1c1f" || lumDiff < 0.12;
    return {
      fill: chosenEye,
      stroke: needsBorder ? ink : undefined,
      strokeWidth: needsBorder ? 1.4 : undefined,
    };
  }

  const LAYER_ORDER = [
    "backdrop",
    "back_hair",
    "ears_and_head",
    "blush",
    "lower_facial_hair",
    "nose",
    "eyes",
    "eyebrows",
    "face_details",
    "mouth",
    "mustache",
    "front_hair",
    "eyewear",
    "earrings",
    "headwear",
    "frame_border",
  ];

  const HEADWEAR_RULES = {
    none: { hairClip: "none", clipBackY: null },
    headband: { hairClip: "band_over", clipBackY: null },
    crown: { hairClip: "band_over", clipBackY: null },
    halo: { hairClip: "band_over", clipBackY: null },
    horns: { hairClip: "band_over", clipBackY: null },
    cat_ears: { hairClip: "band_over", clipBackY: null },
    bunny_ears: { hairClip: "band_over", clipBackY: null },
    bow: { hairClip: "band_over", clipBackY: null },
    headphones: { hairClip: "band_over", clipBackY: null },
    party_hat: { hairClip: "band_over", clipBackY: null },
    cap: { hairClip: "full_cover", clipBackY: 30.5 },
    backwards_cap: { hairClip: "full_cover", clipBackY: 30.5 },
    snapback: { hairClip: "full_cover", clipBackY: 31 },
    beanie: { hairClip: "full_cover", clipBackY: 31 },
    turban: { hairClip: "full_cover", clipBackY: 33 },
    witch_hat: { hairClip: "full_cover", clipBackY: 30 },
    top_hat: { hairClip: "full_cover", clipBackY: 30 },
    fedora: { hairClip: "full_cover", clipBackY: 30 },
    beret: { hairClip: "full_cover", clipBackY: 30.5 },
    viking: { hairClip: "full_cover", clipBackY: 30.5 },
    hijab: { hairClip: "hijab_cover", clipBackY: null },
  };

  const LAYER_RULES = {
    order: LAYER_ORDER,
    headwearRules: HEADWEAR_RULES,
    compatibilityNotes: [
      "full_cover headwear hides front hair and high crown buns while clipping back hair below clipBackY.",
      "hijab_cover hides both front and back hair while wrapping around the active head shape.",
      "band_over headwear renders over front hair using head width plus hair padding.",
      "eyewear renders after front hair and before top headwear, and earrings fit every head earlobe.",
      "eyewear, headwear, earrings, and face_details can all be combined independently.",
      "mouth renders over lower_facial_hair (beard/goatee) and beneath mustache (handlebar/walrus).",
    ],
  };

  const HEAD_PROFILES = {
    heart: [
      [27.5, 0],
      [25, 11.5],
      [27.5, 20.5],
      [34, 26.5],
      [41, 28.5],
      [50, 26.5],
      [60, 22],
      [72, 13.5],
      [83.5, 0],
    ],
    diamond: [
      [23, 0],
      [29, 13.5],
      [41, 23],
      [54, 28.5],
      [67, 23.5],
      [77, 13],
      [84, 0],
    ],
    pear: [
      [25, 0],
      [28, 12.5],
      [35, 20.5],
      [44, 24],
      [54, 27],
      [65, 29.5],
      [75, 26.5],
      [81, 16],
      [83, 0],
    ],
    chiseled: [
      [26, 0],
      [26.5, 17],
      [31, 25],
      [39, 27.5],
      [61, 27.5],
      [74, 20.5],
      [83, 11.5],
      [83.5, 0],
    ],
    hex: [
      [25, 0],
      [25, 15],
      [37, 27],
      [68, 27],
      [82, 13],
      [82, 0],
    ],
  };

  function interpProfileWidth(pts, y) {
    // Heart has a tiny dip at dx=0..20.5 before y=27.5; clamp interpolation start at first monotonic descent from min-y shoulder
    let startIdx = 0;
    if (pts === HEAD_PROFILES.heart && y >= 27.5) startIdx = 2;
    if (y <= pts[startIdx][0]) return pts[startIdx][1];
    if (y >= pts[pts.length - 1][0]) return 0;
    for (let i = startIdx; i < pts.length - 1; i += 1) {
      const [y0, w0] = pts[i];
      const [y1, w1] = pts[i + 1];
      if (y >= y0 && y <= y1) {
        const u = y1 === y0 ? 0 : (y - y0) / (y1 - y0);
        return w0 + u * (w1 - w0);
      }
    }
    return 0;
  }

  function resamplePolyline(poly, steps) {
    const cumLen = [0];
    for (let i = 1; i < poly.length; i += 1) {
      const dx = poly[i].x - poly[i - 1].x;
      const dy = poly[i].y - poly[i - 1].y;
      cumLen.push(cumLen[i - 1] + Math.hypot(dx, dy));
    }
    const total = cumLen[cumLen.length - 1] || 1;
    const out = [];
    for (let s = 0; s <= steps; s += 1) {
      const t = s / steps;
      const target = t * total;
      let seg = 0;
      while (seg < cumLen.length - 2 && cumLen[seg + 1] < target) {
        seg += 1;
      }
      const span = cumLen[seg + 1] - cumLen[seg] || 1;
      const u = (target - cumLen[seg]) / span;
      out.push({
        x: poly[seg].x + u * (poly[seg + 1].x - poly[seg].x),
        y: poly[seg].y + u * (poly[seg + 1].y - poly[seg].y),
        t,
      });
    }
    return out;
  }

  function headChinY(head) {
    if (head === "oval" || head === "diamond") return 84;
    if (head === "long") return 85.5;
    if (head === "wide") return 80.5;
    if (head === "pear") return 83;
    if (head === "heart" || head === "chiseled") return 83.5;
    return 82;
  }

  function headHalfWidthAtY(head, y) {
    if (HEAD_PROFILES[head]) {
      return interpProfileWidth(HEAD_PROFILES[head], y);
    }
    if (head === "oval") {
      const dy = (54 - y) / 30;
      if (Math.abs(dy) >= 1) return 0;
      return 25.5 * Math.sqrt(1 - dy * dy);
    }
    if (head === "wide") {
      const dy = (54 - y) / 26.5;
      if (Math.abs(dy) >= 1) return 0;
      return 30.5 * Math.sqrt(1 - dy * dy);
    }
    if (head === "long") {
      if (y < 22.5 || y > 85.5) return 0;
      if (y >= 44.5 && y <= 63.5) return 23.5;
      const dy = y < 44.5 ? 44.5 - y : y - 63.5;
      return 1.5 + Math.sqrt(Math.max(0, 22 * 22 - dy * dy));
    }
    if (head === "square") {
      if (y >= 41 && y <= 67) return 27;
      if (y < 26 || y > 82) return 0;
      const dy = y < 41 ? 41 - y : y - 67;
      return 12 + Math.sqrt(Math.max(0, 225 - dy * dy));
    }
    const dy = 54 - y;
    if (Math.abs(dy) >= 28) return 0;
    return Math.sqrt(28 * 28 - dy * dy);
  }

  function headUpperPerimeter(head, yBottom = 44, steps = 24) {
    const pts = HEAD_PROFILES[head];
    if (pts) {
      const wBot = interpProfileWidth(pts, yBottom);
      const upperSide = [];
      for (const [py, pw] of pts) {
        if (py < yBottom) upperSide.push({ x: 50 + pw, y: py });
      }
      const leftSide = upperSide
        .slice(1)
        .reverse()
        .map((p) => ({ x: 100 - p.x, y: p.y }));
      const poly = [
        { x: 50 - wBot, y: yBottom },
        ...leftSide,
        { x: 50, y: pts[0][0] },
        ...upperSide.slice(1),
        { x: 50 + wBot, y: yBottom },
      ];
      return resamplePolyline(poly, steps);
    }

    const xL = 50 - headHalfWidthAtY(head, yBottom);
    const xR = 50 + headHalfWidthAtY(head, yBottom);
    const out = [];
    for (let i = 0; i <= steps; i += 1) {
      const t = i / steps;
      const x = xL + t * (xR - xL);
      const dx = Math.abs(x - 50);
      let y;
      if (head === "oval") {
        y = 54 - 30 * Math.sqrt(Math.max(0, 1 - (dx / 25.5) ** 2));
      } else if (head === "wide") {
        y = 54 - 26.5 * Math.sqrt(Math.max(0, 1 - (dx / 30.5) ** 2));
      } else if (head === "long") {
        const rx = Math.max(0, dx - 1.5);
        y = 44.5 - Math.sqrt(Math.max(0, 22 * 22 - rx * rx));
      } else if (head === "square") {
        if (dx <= 12) {
          y = 26;
        } else {
          const rx = Math.min(15, dx - 12);
          y = 41 - Math.sqrt(Math.max(0, 225 - rx * rx));
        }
      } else {
        y = 54 - Math.sqrt(Math.max(0, 28 * 28 - dx * dx));
      }
      out.push({ x, y, t });
    }
    return out;
  }

  function headLowerPerimeter(head, yTop = 52, extraChin = 1.6, steps = 28) {
    const pts = HEAD_PROFILES[head];
    if (pts) {
      const wTop = interpProfileWidth(pts, yTop);
      const lowerRight = [{ x: 50 + wTop, y: yTop }];
      for (const [py, pw] of pts) {
        if (py > yTop) lowerRight.push({ x: 50 + pw, y: py });
      }
      const lowerLeft = lowerRight
        .slice(0, -1)
        .reverse()
        .map((p) => ({ x: 100 - p.x, y: p.y }));
      const raw = [...lowerRight, ...lowerLeft];
      const sampled = resamplePolyline(raw, steps);
      return sampled.map((p) => {
        const env = Math.sin(Math.PI * p.t);
        const dirX = p.x > 50 ? 1 : p.x < 50 ? -1 : 0;
        return {
          x: +(p.x + dirX * extraChin * 0.45 * env).toFixed(2),
          y: +(p.y + extraChin * env * (p.y > 68 ? 1 : 0.4)).toFixed(2),
        };
      });
    }

    const out = [];
    for (let i = 0; i <= steps; i += 1) {
      const t = i / steps;
      const angle = t * Math.PI; // 0 (right) -> pi/2 (chin) -> pi (left)
      let x;
      let y;
      const env = Math.sin(angle);
      if (head === "oval") {
        x = 50 + (25.5 + extraChin * 0.55 * env) * Math.cos(angle);
        y = 54 + (30 + extraChin * env) * Math.sin(angle);
      } else if (head === "wide") {
        x = 50 + (30.5 + extraChin * 0.45 * env) * Math.cos(angle);
        y = 54 + (26.5 + extraChin * env) * Math.sin(angle);
      } else if (head === "long") {
        const halfW = 23.5 + extraChin * 0.45 * env;
        x = 50 + halfW * Math.cos(angle);
        const dx = Math.max(0, Math.abs(x - 50) - 1.5);
        y = 63.5 + Math.sqrt(Math.max(0, 22 * 22 - dx * dx)) + extraChin * env;
        y = i === 0 || i === steps ? yTop : Math.max(yTop, y);
      } else if (head === "square") {
        const halfW = 27 + extraChin * 0.45 * env;
        x = 50 + halfW * Math.cos(angle);
        const dx = Math.abs(x - 50);
        if (dx <= 12) {
          y = 82 + extraChin * env;
        } else {
          const rx = Math.min(15, dx - 12);
          y = 67 + Math.sqrt(Math.max(0, 225 - rx * rx)) + extraChin * env;
        }
        y = i === 0 || i === steps ? yTop : Math.max(yTop, y);
      } else {
        const r = 28 + extraChin * env;
        x = 50 + (28 + extraChin * 0.5 * env) * Math.cos(angle);
        y = 54 + r * Math.sin(angle);
      }
      if (i === 0) {
        x = 50 + headHalfWidthAtY(head, yTop);
        y = yTop;
      } else if (i === steps) {
        x = 50 - headHalfWidthAtY(head, yTop);
        y = yTop;
      }
      out.push({ x: +x.toFixed(2), y: +y.toFixed(2) });
    }
    return out;
  }

  function buildFittedHairOuterArc(head, liftAtCrown, sweepBias = 0) {
    const basePts = headUpperPerimeter(head, 44, 24);
    return basePts.map((pt, idx) => {
      const prev = basePts[Math.max(0, idx - 1)];
      const next = basePts[Math.min(basePts.length - 1, idx + 1)];
      const tx = next.x - prev.x;
      const ty = next.y - prev.y;
      const len = Math.hypot(tx, ty) || 1;
      const nx = ty / len;
      const ny = -tx / len;
      const envelope = Math.sin(Math.PI * pt.t);
      const bias = sweepBias ? 1 + sweepBias * (0.5 - pt.t) * envelope : 1;
      const thick = Math.max(0, liftAtCrown * envelope * bias);
      return {
        x: +(pt.x + nx * thick).toFixed(2),
        y: +(pt.y + ny * thick).toFixed(2),
      };
    });
  }

  function svgEl(tag, attrs = {}) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v !== undefined && v !== null) {
        el.setAttribute(k, String(v));
      }
    }
    return el;
  }

  const HEAD_RENDERERS = {
    round(group, faceColor, ink) {
      group.appendChild(
        svgEl("circle", {
          cx: 50,
          cy: 54,
          r: 28,
          fill: faceColor,
          stroke: ink,
          "stroke-width": 2.6,
        })
      );
    },
    oval(group, faceColor, ink) {
      group.appendChild(
        svgEl("ellipse", {
          cx: 50,
          cy: 54,
          rx: 25.5,
          ry: 30,
          fill: faceColor,
          stroke: ink,
          "stroke-width": 2.6,
        })
      );
    },
    square(group, faceColor, ink) {
      group.appendChild(
        svgEl("rect", {
          x: 23,
          y: 26,
          width: 54,
          height: 56,
          rx: 15,
          ry: 15,
          fill: faceColor,
          stroke: ink,
          "stroke-width": 2.6,
        })
      );
    },
    wide(group, faceColor, ink) {
      group.appendChild(
        svgEl("ellipse", {
          cx: 50,
          cy: 54,
          rx: 30.5,
          ry: 26.5,
          fill: faceColor,
          stroke: ink,
          "stroke-width": 2.6,
        })
      );
    },
    long(group, faceColor, ink) {
      group.appendChild(
        svgEl("rect", {
          x: 26.5,
          y: 22.5,
          width: 47,
          height: 63,
          rx: 22,
          ry: 22,
          fill: faceColor,
          stroke: ink,
          "stroke-width": 2.6,
        })
      );
    },
  };

  for (const [key, profile] of Object.entries(HEAD_PROFILES)) {
    HEAD_RENDERERS[key] = (group, faceColor, ink) => {
      const right = profile.map(([y, hw]) => [+(50 + hw).toFixed(2), y]);
      const left = profile
        .slice(1, -1)
        .reverse()
        .map(([y, hw]) => [+(50 - hw).toFixed(2), y]);
      const allPts = [...right, ...left];
      const d = allPts.map(([x, y], idx) => `${idx === 0 ? "M" : "L"}${x} ${y}`).join(" ") + " Z";
      group.appendChild(
        svgEl("path", {
          d,
          fill: faceColor,
          stroke: ink,
          "stroke-width": 2.6,
          "stroke-linejoin": "round",
        })
      );
    };
  }

  const EYE_RENDERERS = {
    dots(group, ink, eyeColor, faceColor) {
      const style = eyeFillStyle(eyeColor, faceColor, ink);
      for (const cx of [39, 61]) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy: 50,
            r: 4.2,
            fill: style.fill,
            stroke: style.stroke,
            "stroke-width": style.strokeWidth,
          })
        );
      }
    },
    wide(group, ink, eyeColor) {
      const iris = eyeColor || DEFAULTS.eye_color;
      for (const cx of [39, 61]) {
        group.appendChild(
          svgEl("ellipse", {
            cx,
            cy: 50,
            rx: 5.6,
            ry: 6.4,
            fill: "#ffffff",
            stroke: ink,
            "stroke-width": 2.8,
          })
        );
        group.appendChild(svgEl("circle", { cx, cy: 50.5, r: 3.4, fill: iris }));
        group.appendChild(svgEl("circle", { cx, cy: 50.5, r: 1.4, fill: "#111827" }));
        group.appendChild(svgEl("circle", { cx: cx + 1.1, cy: 48.8, r: 1.1, fill: "#ffffff" }));
      }
    },
    happy(group, ink) {
      for (const d of ["M33 52 Q39 44 45 52", "M55 52 Q61 44 67 52"]) {
        group.appendChild(
          svgEl("path", {
            d,
            fill: "none",
            stroke: ink,
            "stroke-width": 3.4,
            "stroke-linecap": "round",
          })
        );
      }
    },
    wink(group, ink, eyeColor, faceColor) {
      const style = eyeFillStyle(eyeColor, faceColor, ink);
      group.appendChild(
        svgEl("circle", {
          cx: 39,
          cy: 50,
          r: 4.2,
          fill: style.fill,
          stroke: style.stroke,
          "stroke-width": style.strokeWidth,
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M54.5 51 Q61 44.5 67.5 51",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.4,
          "stroke-linecap": "round",
        })
      );
    },
    sleepy(group, ink, eyeColor, faceColor) {
      const style = eyeFillStyle(eyeColor, faceColor, ink);
      for (const cx of [39, 61]) {
        group.appendChild(
          svgEl("path", {
            d: `M${cx - 5.6} 49.5 L${cx + 5.6} 49.5`,
            fill: "none",
            stroke: ink,
            "stroke-width": 3.2,
            "stroke-linecap": "round",
          })
        );
        group.appendChild(
          svgEl("path", {
            d: `M${cx - 4.7} 50 A4.7 4.7 0 0 0 ${cx + 4.7} 50`,
            fill: style.fill,
          })
        );
      }
    },
    bright(group, ink, eyeColor, faceColor) {
      const style = eyeFillStyle(eyeColor, faceColor, ink);
      for (const cx of [39, 61]) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy: 50,
            r: 5.4,
            fill: style.fill,
            stroke: style.stroke,
            "stroke-width": style.strokeWidth,
          })
        );
        group.appendChild(
          svgEl("circle", { cx: cx - 1.6, cy: 48.1, r: 1.8, fill: "#ffffff" })
        );
        group.appendChild(
          svgEl("circle", { cx: cx + 1.7, cy: 51.8, r: 1, fill: "#ffffff" })
        );
      }
    },
    x_eyes(group, ink) {
      for (const cx of [39, 61]) {
        for (const d of [
          `M${cx - 4.6} 45.4 L${cx + 4.6} 54.6`,
          `M${cx + 4.6} 45.4 L${cx - 4.6} 54.6`,
        ]) {
          group.appendChild(
            svgEl("path", {
              d,
              fill: "none",
              stroke: ink,
              "stroke-width": 3.5,
              "stroke-linecap": "round",
            })
          );
        }
      }
    },
    squint(group, ink) {
      for (const d of [
        "M33.5 45 L44.5 50 L33.5 55",
        "M66.5 45 L55.5 50 L66.5 55",
      ]) {
        group.appendChild(
          svgEl("path", {
            d,
            fill: "none",
            stroke: ink,
            "stroke-width": 3.5,
            "stroke-linecap": "round",
            "stroke-linejoin": "round",
          })
        );
      }
    },
    side_eye(group, ink, eyeColor) {
      const iris = eyeColor || DEFAULTS.eye_color;
      for (const cx of [39, 61]) {
        group.appendChild(
          svgEl("ellipse", {
            cx,
            cy: 50,
            rx: 5.8,
            ry: 5.0,
            fill: "#ffffff",
            stroke: ink,
            "stroke-width": 2.7,
          })
        );
        group.appendChild(svgEl("circle", { cx: cx + 2.3, cy: 50.2, r: 3.1, fill: iris }));
        group.appendChild(svgEl("circle", { cx: cx + 2.5, cy: 50.2, r: 1.2, fill: "#111827" }));
        group.appendChild(svgEl("circle", { cx: cx + 3.2, cy: 49.0, r: 1.0, fill: "#ffffff" }));
      }
    },
    stars(group, ink) {
      for (const cx of [39, 61]) {
        group.appendChild(
          svgEl("path", {
            d:
              `M${cx} 42.6 L${cx + 2.2} 47.8 L${cx + 7.4} 50 ` +
              `L${cx + 2.2} 52.2 L${cx} 57.4 L${cx - 2.2} 52.2 ` +
              `L${cx - 7.4} 50 L${cx - 2.2} 47.8 Z`,
            fill: "#fbbf24",
            stroke: ink,
            "stroke-width": 2.1,
            "stroke-linejoin": "round",
          })
        );
      }
    },
    hearts(group, ink) {
      for (const cx of [39, 61]) {
        group.appendChild(
          svgEl("path", {
            d: `M${cx} 56 C${cx - 7.5} 51 ${cx - 7.5} 43.5 ${cx - 3.2} 43.5 C${cx - 1.1} 43.5 ${cx} 45 ${cx} 46.2 C${cx} 45 ${cx + 1.1} 43.5 ${cx + 3.2} 43.5 C${cx + 7.5} 43.5 ${cx + 7.5} 51 ${cx} 56 Z`,
            fill: "#ef4444",
            stroke: ink,
            "stroke-width": 2.0,
            "stroke-linejoin": "round",
          })
        );
      }
    },
    spiral(group, ink) {
      for (const cx of [39, 61]) {
        group.appendChild(
          svgEl("path", {
            d: `M${cx} 50 m0 -0.5 a1.2 1.2 0 1 1 -1.2 1.2 a2.6 2.6 0 1 1 2.8 2.4 a4.4 4.4 0 1 1 -4.6 -4.6 a5.8 5.8 0 0 1 7.6 0`,
            fill: "none",
            stroke: ink,
            "stroke-width": 2.3,
            "stroke-linecap": "round",
          })
        );
      }
    },
    lashed(group, ink, eyeColor) {
      const iris = eyeColor || DEFAULTS.eye_color;
      for (const [cx, dir] of [
        [39, -1],
        [61, 1],
      ]) {
        group.appendChild(
          svgEl("path", {
            d: `M${cx + dir * 4.5} 45.5 L${cx + dir * 7.8} 42 M${cx + dir * 5.8} 48 L${cx + dir * 8.8} 46.5`,
            stroke: ink,
            "stroke-width": 2.2,
            "stroke-linecap": "round",
          })
        );
        group.appendChild(
          svgEl("ellipse", {
            cx,
            cy: 50,
            rx: 5.5,
            ry: 5.4,
            fill: "#ffffff",
            stroke: ink,
            "stroke-width": 2.6,
          })
        );
        group.appendChild(svgEl("circle", { cx, cy: 50.3, r: 3.1, fill: iris }));
        group.appendChild(svgEl("circle", { cx, cy: 50.3, r: 1.2, fill: "#111827" }));
        group.appendChild(svgEl("circle", { cx: cx + 1, cy: 48.9, r: 1.0, fill: "#ffffff" }));
      }
    },
    angry(group, ink, eyeColor) {
      const iris = eyeColor || DEFAULTS.eye_color;
      for (const [cx, slope] of [
        [39, 1],
        [61, -1],
      ]) {
        const yL = 47 - slope * 2.2;
        const yR = 47 + slope * 2.2;
        group.appendChild(
          svgEl("path", {
            d: `M${cx - 5.8} ${yL} L${cx + 5.8} ${yR} A5.8 5.4 0 1 1 ${cx - 5.8} ${yL} Z`,
            fill: "#ffffff",
            stroke: ink,
            "stroke-width": 2.5,
            "stroke-linejoin": "round",
          })
        );
        group.appendChild(svgEl("circle", { cx, cy: 51, r: 2.8, fill: iris }));
        group.appendChild(svgEl("circle", { cx, cy: 51, r: 1.1, fill: "#111827" }));
      }
    },
    sad(group, ink, eyeColor) {
      const iris = eyeColor || DEFAULTS.eye_color;
      for (const cx of [39, 61]) {
        group.appendChild(
          svgEl("ellipse", {
            cx,
            cy: 50.5,
            rx: 5.8,
            ry: 6.2,
            fill: "#ffffff",
            stroke: ink,
            "stroke-width": 2.6,
          })
        );
        group.appendChild(svgEl("circle", { cx, cy: 51.2, r: 3.4, fill: iris }));
        group.appendChild(svgEl("circle", { cx: cx - 1.4, cy: 49.0, r: 1.6, fill: "#ffffff" }));
        group.appendChild(svgEl("circle", { cx: cx + 1.5, cy: 52.8, r: 1.1, fill: "#ffffff" }));
      }
    },
    bored(group, ink, eyeColor) {
      const iris = eyeColor || DEFAULTS.eye_color;
      for (const cx of [39, 61]) {
        group.appendChild(
          svgEl("path", {
            d: `M${cx - 5.6} 49 L${cx + 5.6} 49 A5.6 5.2 0 1 1 ${cx - 5.6} 49 Z`,
            fill: "#ffffff",
            stroke: ink,
            "stroke-width": 2.6,
            "stroke-linejoin": "round",
          })
        );
        group.appendChild(svgEl("circle", { cx, cy: 51, r: 2.8, fill: iris }));
        group.appendChild(svgEl("circle", { cx, cy: 51, r: 1.1, fill: "#111827" }));
      }
    },
    dizzy(group, ink, eyeColor) {
      const iris = eyeColor || DEFAULTS.eye_color;
      group.appendChild(
        svgEl("ellipse", {
          cx: 38.5,
          cy: 49.5,
          rx: 6.3,
          ry: 6.8,
          fill: "#ffffff",
          stroke: ink,
          "stroke-width": 2.7,
        })
      );
      group.appendChild(svgEl("circle", { cx: 38.5, cy: 50, r: 3.3, fill: iris }));
      group.appendChild(svgEl("circle", { cx: 39.6, cy: 48.5, r: 1.1, fill: "#ffffff" }));
      group.appendChild(
        svgEl("circle", {
          cx: 61.5,
          cy: 50.5,
          r: 3.6,
          fill: "#ffffff",
          stroke: ink,
          "stroke-width": 2.5,
        })
      );
      group.appendChild(svgEl("circle", { cx: 61.5, cy: 50.5, r: 1.6, fill: "#111827" }));
    },
    money(group, ink) {
      for (const cx of [39, 61]) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy: 50,
            r: 5.8,
            fill: "#dcfce7",
            stroke: ink,
            "stroke-width": 2.2,
          })
        );
        group.appendChild(
          svgEl("path", {
            d: `M${cx} 45.2 L${cx} 54.8 M${cx + 2.5} 47.2 Q${cx - 2.6} 46.8 ${cx - 2} 49.6 Q${cx + 2.8} 50.6 ${cx + 2} 52.8 Q${cx - 2.4} 53.2 ${cx - 2.6} 52.2`,
            fill: "none",
            stroke: "#15803d",
            "stroke-width": 1.9,
            "stroke-linecap": "round",
          })
        );
      }
    },
    cyclops(group, ink, eyeColor) {
      const iris = eyeColor || DEFAULTS.eye_color;
      group.appendChild(
        svgEl("ellipse", {
          cx: 50,
          cy: 49.5,
          rx: 9.6,
          ry: 8.6,
          fill: "#ffffff",
          stroke: ink,
          "stroke-width": 2.9,
        })
      );
      group.appendChild(svgEl("circle", { cx: 50, cy: 50, r: 5.0, fill: iris }));
      group.appendChild(svgEl("circle", { cx: 50, cy: 50, r: 2.2, fill: "#111827" }));
      group.appendChild(svgEl("circle", { cx: 52, cy: 47.6, r: 1.7, fill: "#ffffff" }));
    },
    cat_eyes(group, ink, eyeColor) {
      const iris = eyeColor === "#1b1c1f" ? "#eab308" : eyeColor;
      for (const cx of [39, 61]) {
        group.appendChild(
          svgEl("path", {
            d: `M${cx - 6.2} 50 Q${cx} 42.5 ${cx + 6.2} 50 Q${cx} 57.5 ${cx - 6.2} 50 Z`,
            fill: iris,
            stroke: ink,
            "stroke-width": 2.4,
            "stroke-linejoin": "round",
          })
        );
        group.appendChild(svgEl("ellipse", { cx, cy: 50, rx: 1.5, ry: 4.3, fill: "#111827" }));
      }
    },
  };

  const EYEBROW_SPECS = {
    none: { paths: [] },
    neutral: { paths: ["M33 38.8 L45 38.8", "M55 38.8 L67 38.8"], strokeWidth: 3.2 },
    arched: {
      paths: ["M32.5 40 Q39 33.5 45.5 39", "M54.5 39 Q61 33.5 67.5 40"],
      strokeWidth: 3.2,
    },
    raised: {
      paths: ["M32.5 37 Q39 30.5 45.5 36", "M54.5 36 Q61 30.5 67.5 37"],
      strokeWidth: 3.2,
    },
    furrowed: { paths: ["M32.5 36 L45.5 41.5", "M54.5 41.5 L67.5 36"], strokeWidth: 3.2 },
    thick: { paths: ["M32 38.6 L45.5 37.8", "M54.5 37.8 L68 38.6"], strokeWidth: 4.8 },
    unibrow: { paths: ["M32 38.5 Q50 40.5 68 38.5"], strokeWidth: 4.0 },
    worried: { paths: ["M32.5 41 L45 36.2", "M55 36.2 L67.5 41"], strokeWidth: 3.3 },
    skeptical: {
      paths: ["M32.5 37 Q39 31.5 45.5 36.5", "M54.5 40 L67.5 40"],
      strokeWidth: 3.3,
    },
    cocked: {
      paths: ["M32.5 39.5 L45.5 41.5", "M54.5 36.5 Q61 31.5 67.5 37"],
      strokeWidth: 3.3,
    },
    round_dots: {
      dots: [
        [39, 36.5],
        [61, 36.5],
      ],
    },
    bushy: {
      paths: [
        "M32 39 L35.5 35.5 L39 38.2 L42.5 35.5 L46 39",
        "M54 39 L57.5 35.5 L61 38.2 L64.5 35.5 L68 39",
      ],
      strokeWidth: 4.0,
    },
    thin: {
      paths: ["M33 38 Q39 34 45 38", "M55 38 Q61 34 67 38"],
      strokeWidth: 1.9,
    },
    angled: {
      paths: ["M32 39 L39.5 34 L45.5 38.5", "M54.5 38.5 L60.5 34 L68 39"],
      strokeWidth: 3.3,
    },
  };

  const NOSE_RENDERERS = {
    none() {},
    button(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M47.4 57.5 Q50 60.4 52.6 57.5",
          fill: "none",
          stroke: ink,
          "stroke-width": 2.6,
          "stroke-linecap": "round",
          "data-part": "nose",
        })
      );
    },
    pointed(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M50 51.5 L53.5 58.2 L48 59",
          fill: "none",
          stroke: ink,
          "stroke-width": 2.5,
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
          "data-part": "nose",
        })
      );
    },
    round_bulb(group, ink, faceColor) {
      group.appendChild(
        svgEl("ellipse", {
          cx: 50,
          cy: 57,
          rx: 4.2,
          ry: 3.0,
          fill: faceColor,
          stroke: ink,
          "stroke-width": 2.3,
          "data-part": "nose",
        })
      );
    },
    clown(group, ink) {
      group.appendChild(
        svgEl("circle", {
          cx: 50,
          cy: 57,
          r: 4.6,
          fill: "#ef4444",
          stroke: ink,
          "stroke-width": 2.1,
          "data-part": "nose",
        })
      );
      group.appendChild(svgEl("circle", { cx: 48.5, cy: 55.6, r: 1.3, fill: "#ffffff" }));
    },
    wide(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M45.2 57.2 Q47.5 59.8 50 58.2 Q52.5 59.8 54.8 57.2",
          fill: "none",
          stroke: ink,
          "stroke-width": 2.5,
          "stroke-linecap": "round",
          "data-part": "nose",
        })
      );
    },
    snub(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M50 52 L53.6 58.6 L46.4 58.6 Z",
          fill: "rgba(0,0,0,0.12)",
          stroke: ink,
          "stroke-width": 2.2,
          "stroke-linejoin": "round",
          "data-part": "nose",
        })
      );
    },
  };

  const MOUTH_RENDERERS = {
    smile(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M40 65 Q50 74.5 60 65",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.4,
          "stroke-linecap": "round",
        })
      );
    },
    grin(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M38 64 Q50 77.5 62 64 Z",
          fill: "#ffffff",
          stroke: ink,
          "stroke-width": 3.0,
          "stroke-linejoin": "round",
        })
      );
    },
    open(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M39.5 63.5 Q50 65.5 60.5 63.5 Q59 76.5 50 76.5 Q41 76.5 39.5 63.5 Z",
          fill: "#8c1d2b",
          stroke: ink,
          "stroke-width": 3.0,
          "stroke-linejoin": "round",
        })
      );
      group.appendChild(
        svgEl("ellipse", { cx: 50, cy: 73, rx: 4.8, ry: 2.5, fill: "#ef6f7c" })
      );
    },
    smirk(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M42 68.5 Q52.5 70 60.5 63",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.4,
          "stroke-linecap": "round",
        })
      );
    },
    flat(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M41 67.5 L59 67.5",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.4,
          "stroke-linecap": "round",
        })
      );
    },
    surprised(group, ink) {
      group.appendChild(
        svgEl("ellipse", {
          cx: 50,
          cy: 68.5,
          rx: 4.6,
          ry: 5.7,
          fill: "#8c1d2b",
          stroke: ink,
          "stroke-width": 3.0,
        })
      );
    },
    cat(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M40 65.5 Q45 73 50 65.5 Q55 73 60 65.5",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.2,
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
        })
      );
    },
    whistle(group, ink) {
      group.appendChild(
        svgEl("ellipse", {
          cx: 54.5,
          cy: 68.5,
          rx: 3.6,
          ry: 3.8,
          fill: "#8c1d2b",
          stroke: ink,
          "stroke-width": 2.9,
        })
      );
    },
    tongue(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M51.5 67 L51.5 73.5 A4.5 4.5 0 0 0 60.5 73.5 L60.5 65.5 Z",
          fill: "#ef6f7c",
          stroke: ink,
          "stroke-width": 2.6,
          "stroke-linejoin": "round",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M56 68.5 L56 74",
          fill: "none",
          stroke: ink,
          "stroke-width": 1.8,
          "stroke-linecap": "round",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M39 65.5 Q50 71.5 61 65.5",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.3,
          "stroke-linecap": "round",
        })
      );
    },
    fangs(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M38.5 64.5 Q50 76 61.5 64.5 Q50 66.8 38.5 64.5 Z",
          fill: "#8c1d2b",
          stroke: ink,
          "stroke-width": 2.6,
          "stroke-linejoin": "round",
        })
      );
      for (const d of [
        "M41.8 65.2 L44.8 73.2 L47.8 65.8 Z",
        "M52.2 65.8 L55.2 73.2 L58.2 65.2 Z",
      ]) {
        group.appendChild(
          svgEl("path", {
            d,
            fill: "#ffffff",
            stroke: ink,
            "stroke-width": 1.8,
            "stroke-linejoin": "round",
          })
        );
      }
    },
    frown(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M40 72.5 Q50 64 60 72.5",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.4,
          "stroke-linecap": "round",
        })
      );
    },
    zigzag(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M39 68 L44.5 64 L50 70.5 L55.5 64 L61 68",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.2,
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
        })
      );
    },
    big_grin(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M37 64 Q50 65.5 63 64 Q62 77.5 50 77.5 Q38 77.5 37 64 Z",
          fill: "#8c1d2b",
          stroke: ink,
          "stroke-width": 2.9,
          "stroke-linejoin": "round",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M39 64.5 Q50 66 61 64.5 L60 68.5 Q50 69.5 40 68.5 Z",
          fill: "#ffffff",
        })
      );
      group.appendChild(svgEl("ellipse", { cx: 50, cy: 74, rx: 5.5, ry: 2.3, fill: "#ef6f7c" }));
    },
    grimace(group, ink) {
      group.appendChild(
        svgEl("rect", {
          x: 38.5,
          y: 65,
          width: 23,
          height: 7.5,
          rx: 3.5,
          fill: "#ffffff",
          stroke: ink,
          "stroke-width": 2.8,
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M44 65 L44 72.5 M50 65 L50 72.5 M56 65 L56 72.5 M38.5 68.8 L61.5 68.8",
          stroke: ink,
          "stroke-width": 1.6,
        })
      );
    },
    scream(group, ink) {
      group.appendChild(
        svgEl("ellipse", {
          cx: 50,
          cy: 70.5,
          rx: 7.5,
          ry: 8.2,
          fill: "#8c1d2b",
          stroke: ink,
          "stroke-width": 2.8,
        })
      );
      group.appendChild(svgEl("rect", { x: 45, y: 62.6, width: 10, height: 2.8, rx: 1, fill: "#ffffff" }));
      group.appendChild(svgEl("ellipse", { cx: 50, cy: 75.5, rx: 4.2, ry: 2.1, fill: "#ef6f7c" }));
    },
    sad_open(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M39 73 Q50 61.5 61 73 Q50 75.5 39 73 Z",
          fill: "#8c1d2b",
          stroke: ink,
          "stroke-width": 2.8,
          "stroke-linejoin": "round",
        })
      );
      group.appendChild(svgEl("ellipse", { cx: 50, cy: 72, rx: 4.2, ry: 1.8, fill: "#ef6f7c" }));
    },
    kiss(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M44.5 67.5 Q47.2 64.2 50 66.2 Q52.8 64.2 55.5 67.5 Q53 72 50 72 Q47 72 44.5 67.5 Z",
          fill: "#e11d48",
          stroke: ink,
          "stroke-width": 2.2,
          "stroke-linejoin": "round",
        })
      );
    },
    drool(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M54.5 68 L54.5 75.5 A2.6 2.6 0 1 0 59.7 75.5 L59.7 66 Z",
          fill: "#38bdf8",
          stroke: "#0369a1",
          "stroke-width": 1.6,
          "stroke-linejoin": "round",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M40 65 Q50 73.5 60 65",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.4,
          "stroke-linecap": "round",
        })
      );
    },
    bubblegum(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M41 68.5 L52 67.5",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.0,
          "stroke-linecap": "round",
        })
      );
      group.appendChild(
        svgEl("circle", {
          cx: 57.5,
          cy: 69.5,
          r: 6.8,
          fill: "#f472b6",
          stroke: ink,
          "stroke-width": 2.2,
        })
      );
      group.appendChild(svgEl("circle", { cx: 55.2, cy: 67.2, r: 1.8, fill: "rgba(255,255,255,0.65)" }));
    },
    zipper(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M39.5 68 L60.5 68 M43.5 64.5 L43.5 71.5 M48 64.5 L48 71.5 M52.5 64.5 L52.5 71.5 M57 64.5 L57 71.5",
          fill: "none",
          stroke: ink,
          "stroke-width": 2.6,
          "stroke-linecap": "round",
        })
      );
    },
    blep(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M46 66.5 L46 71 A4 4 0 0 0 54 71 L54 66.5 Z",
          fill: "#ef6f7c",
          stroke: ink,
          "stroke-width": 2.4,
          "stroke-linejoin": "round",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M40.5 66.5 L59.5 66.5",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.2,
          "stroke-linecap": "round",
        })
      );
    },
    toothy_smirk(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M52.5 67.8 L56 62.5 L58.5 66.5 Z",
          fill: "#ffffff",
          stroke: ink,
          "stroke-width": 1.8,
          "stroke-linejoin": "round",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M41.5 68.5 Q52 70 60.5 63.5",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.4,
          "stroke-linecap": "round",
        })
      );
    },
    glum(group, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M41.5 68.5 Q50 66 58.5 68.5",
          fill: "none",
          stroke: ink,
          "stroke-width": 3.2,
          "stroke-linecap": "round",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M45.5 72.8 Q50 74.8 54.5 72.8",
          fill: "none",
          stroke: ink,
          "stroke-width": 2.4,
          "stroke-linecap": "round",
        })
      );
    },
    robo_grille(group, ink) {
      group.appendChild(
        svgEl("rect", {
          x: 39,
          y: 64.5,
          width: 22,
          height: 8.2,
          rx: 3,
          fill: "#cbd5e1",
          stroke: ink,
          "stroke-width": 2.6,
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M44.5 65 L44.5 72.2 M50 65 L50 72.2 M55.5 65 L55.5 72.2",
          stroke: ink,
          "stroke-width": 2.1,
        })
      );
    },
  };

  function headTopY(head) {
    if (head === "long") return 22.5;
    if (head === "diamond") return 23;
    if (head === "oval") return 24;
    if (head === "pear" || head === "hex") return 25;
    if (head === "wide") return 27.5;
    if (head === "heart") return 26.5;
    return 26;
  }

  function fittedHairCrownBand(group, head, hairStyle, lift, bangCurveY = 28) {
    const outer = buildFittedHairOuterArc(head, lift);
    const xL = outer[0].x;
    const xEdgeR31 = +(50 + headHalfWidthAtY(head, 31) - 0.4).toFixed(2);
    const xEdgeL31 = +(50 - headHalfWidthAtY(head, 31) + 0.4).toFixed(2);
    const xMidR = +(50 + headHalfWidthAtY(head, 36.5) - 0.3).toFixed(2);
    const xMidL = +(50 - headHalfWidthAtY(head, 36.5) + 0.3).toFixed(2);
    const cmds = outer.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ");
    group.appendChild(
      svgEl("path", {
        d: `${cmds} Q${xMidR} 36.5 ${xEdgeR31} 31 Q50 ${bangCurveY} ${xEdgeL31} 31 Q${xMidL} 36.5 ${xL} 44 Z`,
        fill: hairStyle.fill,
        stroke: hairStyle.stroke,
        "stroke-width": hairStyle.strokeWidth,
        "stroke-linejoin": "round",
        "data-part": "hair-front",
      })
    );
  }

  const CROWN_BACK_HAIRS = new Set([
    "bun",
    "twin_buns",
    "puff",
    "high_ponytail",
    "side_ponytail",
  ]);

  const HAIR_BACK_RENDERERS = {
    bob(group, hairStyle, head = "round") {
      const w50 = Math.max(25, headHalfWidthAtY(head, 50));
      const xL = +(50 - w50 - 3.2).toFixed(2);
      const xR = +(50 + w50 + 3.2).toFixed(2);
      const top = +(headTopY(head) - 8.5).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 50 C${xL - 2} ${top + 8} ${xL + 11} ${top} 50 ${top} C${xR - 11} ${top} ${xR + 2} ${top + 8} ${xR} 50 L${xR + 3} 73 C${xR - 3} 77 ${xR - 8} 76 ${xR - 9} 69 L${xR - 9} 50 L${xL + 9} 50 L${xL + 9} 69 C${xL + 8} 76 ${xL + 3} 77 ${xL - 3} 73 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
        })
      );
    },
    hime(group, hairStyle, head = "round") {
      const w54 = Math.max(25, headHalfWidthAtY(head, 54));
      const xL = +(50 - w54 - 3.5).toFixed(2);
      const xR = +(50 + w54 + 3.5).toFixed(2);
      const top = +(headTopY(head) - 8).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 52 C${xL - 1} ${top + 10} 34 ${top} 50 ${top} C66 ${top} ${xR + 1} ${top + 10} ${xR} 52 L${xR + 2} 96 L${xL - 2} 96 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
        })
      );
    },
    long_straight(group, hairStyle, head = "round") {
      HAIR_BACK_RENDERERS.hime(group, hairStyle, head);
    },
    long_wavy(group, hairStyle, head = "round") {
      const w54 = Math.max(25, headHalfWidthAtY(head, 54));
      const xL = +(50 - w54 - 4.5).toFixed(2);
      const xR = +(50 + w54 + 4.5).toFixed(2);
      const top = +(headTopY(head) - 8).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d:
            `M${xL} 50 C${xL - 2} ${top + 8} 34 ${top} 50 ${top} C66 ${top} ${xR + 2} ${top + 8} ${xR} 50 ` +
            `Q${xR + 7} 63 ${xR + 2} 75 Q${xR + 7} 86 ${xR + 1} 98 L${xL - 1} 98 ` +
            `Q${xL - 7} 86 ${xL - 2} 75 Q${xL - 7} 63 ${xL} 50 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
        })
      );
    },
    shag(group, hairStyle, head = "round") {
      const w50 = Math.max(25, headHalfWidthAtY(head, 50));
      const xL = +(50 - w50 - 4).toFixed(2);
      const xR = +(50 + w50 + 4).toFixed(2);
      const top = +(headTopY(head) - 8).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 46 C${xL} ${top + 8} 35 ${top} 50 ${top} C65 ${top} ${xR} ${top + 8} ${xR} 46 L${xR + 7} 60 L${xR - 1} 65 L${xR + 3} 74 L${xR - 8} 70 L${xL + 8} 70 L${xL - 3} 74 L${xL + 1} 65 L${xL - 7} 60 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
        })
      );
    },
    curly(group, hairStyle, head = "round") {
      const w48 = Math.max(25, headHalfWidthAtY(head, 48));
      const xL = +(50 - w48 - 4).toFixed(2);
      const xR = +(50 + w48 + 4).toFixed(2);
      const top = +(headTopY(head) - 10).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 48 C${xL - 7} 44 ${xL - 6} 32 ${xL + 2} 29 C${xL + 1} ${top + 5} 34 ${top} 42 ${top + 4} C47 ${top - 3} 58 ${top - 3} 62 ${top + 4} C71 ${top + 1} ${xR + 3} 22 ${xR - 1} 31 C${xR + 7} 35 ${xR + 6} 46 ${xR} 50 L${xR - 3} 62 L${xL + 3} 62 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
        })
      );
    },
    coily(group, hairStyle, head = "round") {
      const w46 = Math.max(25, headHalfWidthAtY(head, 46));
      const xL = +(50 - w46 - 4.5).toFixed(2);
      const xR = +(50 + w46 + 4.5).toFixed(2);
      const top = +(headTopY(head) - 8).toFixed(2);
      const puffs = [
        [xL + 2, 46, 7.5],
        [xL + 1, 34, 8],
        [xL + 9, top + 7, 8.2],
        [50, top + 4, 9],
        [xR - 9, top + 7, 8.2],
        [xR - 1, 34, 8],
        [xR - 2, 46, 7.5],
      ];
      for (const [cx, cy, r] of puffs) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy,
            r,
            fill: hairStyle.fill,
            stroke: hairStyle.stroke,
            "stroke-width": hairStyle.strokeWidth,
          })
        );
      }
      group.appendChild(
        svgEl("rect", {
          x: xL + 4,
          y: top + 6,
          width: xR - xL - 8,
          height: 36,
          rx: 10,
          fill: hairStyle.fill,
        })
      );
    },
    afro(group, hairStyle, head = "round") {
      const w50 = Math.max(26, headHalfWidthAtY(head, 50));
      const rx = +(w50 + 13).toFixed(2);
      const cy = +(headTopY(head) + 17).toFixed(2);
      group.appendChild(
        svgEl("ellipse", {
          cx: 50,
          cy,
          rx,
          ry: 31,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
        })
      );
    },
    puff(group, hairStyle, head = "round") {
      const top = +(headTopY(head) - 9).toFixed(2);
      group.appendChild(
        svgEl("circle", {
          cx: 50,
          cy: top,
          r: 15.5,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
        })
      );
    },
    bun(group, hairStyle, head = "round") {
      const top = +(headTopY(head) - 9.5).toFixed(2);
      group.appendChild(
        svgEl("circle", {
          cx: 50,
          cy: top,
          r: 10.5,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
        })
      );
    },
    twin_buns(group, hairStyle, head = "round") {
      const top = +(headTopY(head) - 5.5).toFixed(2);
      const offset = +(Math.max(21, headHalfWidthAtY(head, 32) + 4)).toFixed(2);
      for (const cx of [50 - offset, 50 + offset]) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy: top,
            r: 10.5,
            fill: hairStyle.fill,
            stroke: hairStyle.stroke,
            "stroke-width": hairStyle.strokeWidth,
          })
        );
      }
    },
    high_ponytail(group, hairStyle, head = "round") {
      const top = +(headTopY(head) - 10).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M50 ${top} C68 ${top - 5} 88 ${top + 6} 85 45 C82 54 74 52 72 42 C72 26 62 21 50 22 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
        })
      );
    },
    side_ponytail(group, hairStyle, head = "round") {
      const edgeX = +(50 + headHalfWidthAtY(head, 36)).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${edgeX - 4} 32 C${edgeX + 12} 22 ${edgeX + 19} 40 ${edgeX + 14} 66 C${edgeX + 8} 69 ${edgeX + 3} 62 ${edgeX + 5} 48 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
        })
      );
      group.appendChild(
        svgEl("rect", {
          x: edgeX - 1,
          y: 30,
          width: 4.5,
          height: 6,
          rx: 2,
          fill: "#ef4444",
          stroke: "#1f2328",
          "stroke-width": 1.3,
        })
      );
    },
    pigtails(group, hairStyle, head = "round") {
      const w44 = headHalfWidthAtY(head, 44);
      for (const dir of [-1, 1]) {
        const ax = +(50 + dir * (w44 - 1)).toFixed(2);
        group.appendChild(
          svgEl("path", {
            d: `M${ax} 44 C${ax + dir * 13} 42 ${ax + dir * 18} 62 ${ax + dir * 13} 79 C${ax + dir * 5} 80 ${ax + dir * 2} 66 ${ax + dir * 2} 54 Z`,
            fill: hairStyle.fill,
            stroke: hairStyle.stroke,
            "stroke-width": hairStyle.strokeWidth,
            "stroke-linejoin": "round",
          })
        );
        group.appendChild(
          svgEl("circle", {
            cx: ax + dir * 2,
            cy: 45,
            r: 2.8,
            fill: "#ec4899",
            stroke: "#1f2328",
            "stroke-width": 1.4,
          })
        );
      }
    },
    braids(group, hairStyle, head = "round") {
      const w54 = Math.max(25, headHalfWidthAtY(head, 54));
      for (const dir of [-1, 1]) {
        for (const offset of [0, 5.5]) {
          const cx = +(50 + dir * (w54 + 1.5 + offset)).toFixed(2);
          group.appendChild(
            svgEl("rect", {
              x: cx - 3.2,
              y: 35,
              width: 6.4,
              height: 52,
              rx: 3.2,
              fill: hairStyle.fill,
              stroke: hairStyle.stroke,
              "stroke-width": 1.8,
            })
          );
          for (let yy = 44; yy <= 80; yy += 9) {
            group.appendChild(
              svgEl("path", {
                d: `M${cx - 2.6} ${yy} L${cx + 2.6} ${yy + 2.5}`,
                stroke: hairStyle.stroke,
                "stroke-width": 1.3,
              })
            );
          }
          group.appendChild(
            svgEl("circle", { cx, cy: 86, r: 2.8, fill: "#fbbf24", stroke: "#1f2328", "stroke-width": 1.3 })
          );
        }
      }
    },
    twin_braids(group, hairStyle, head = "round") {
      const w58 = Math.max(23, headHalfWidthAtY(head, 58));
      for (const dir of [-1, 1]) {
        const cx = +(50 + dir * (w58 + 2.5)).toFixed(2);
        for (const yy of [46, 56, 66, 76]) {
          group.appendChild(
            svgEl("ellipse", {
              cx,
              cy: yy,
              rx: 5.2,
              ry: 6.2,
              fill: hairStyle.fill,
              stroke: hairStyle.stroke,
              "stroke-width": 2.0,
            })
          );
        }
        group.appendChild(
          svgEl("path", {
            d: `M${cx - 3.2} 81 L${cx + 3.2} 81 L${cx} 90 Z`,
            fill: hairStyle.fill,
            stroke: hairStyle.stroke,
            "stroke-width": 1.8,
            "stroke-linejoin": "round",
          })
        );
        group.appendChild(
          svgEl("rect", {
            x: cx - 3.8,
            y: 78,
            width: 7.6,
            height: 3.4,
            rx: 1.5,
            fill: "#ef4444",
            stroke: "#1f2328",
            "stroke-width": 1.2,
          })
        );
      }
    },
    locs(group, hairStyle, head = "round") {
      const w54 = Math.max(25, headHalfWidthAtY(head, 54));
      for (const dir of [-1, 1]) {
        for (const [offset, bottomY] of [
          [0, 88],
          [6.5, 83],
          [12.5, 74],
        ]) {
          const cx = +(50 + dir * (w54 + offset)).toFixed(2);
          group.appendChild(
            svgEl("rect", {
              x: cx - 4.0,
              y: 30,
              width: 8.0,
              height: bottomY - 30,
              rx: 4.0,
              fill: hairStyle.fill,
              stroke: hairStyle.stroke,
              "stroke-width": 1.9,
            })
          );
        }
      }
    },
  };

  const HAIR_FRONT_RENDERERS = {
    none() {},
    bald_shine(group, head) {
      const top = +(headTopY(head) + 5.5).toFixed(2);
      group.appendChild(
        svgEl("ellipse", {
          cx: 41.5,
          cy: top,
          rx: 5.8,
          ry: 2.5,
          transform: `rotate(-22 41.5 ${top})`,
          fill: "#ffffff",
          opacity: "0.75",
          "data-part": "hair-front",
        })
      );
    },
    buzz(group, head, hairStyle) {
      const outer = buildFittedHairOuterArc(head, 1.8);
      const xL = outer[0].x;
      const xEdgeR31 = +(50 + headHalfWidthAtY(head, 31) - 0.3).toFixed(2);
      const xEdgeL31 = +(50 - headHalfWidthAtY(head, 31) + 0.3).toFixed(2);
      const xMidR = +(50 + headHalfWidthAtY(head, 36.5) - 0.2).toFixed(2);
      const xMidL = +(50 - headHalfWidthAtY(head, 36.5) + 0.2).toFixed(2);
      const cmds = outer.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ");
      group.appendChild(
        svgEl("path", {
          d: `${cmds} Q${xMidR} 36.5 ${xEdgeR31} 31 Q50 32.5 ${xEdgeL31} 31 Q${xMidL} 36.5 ${xL} 44 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": Math.min(hairStyle.strokeWidth, 1.8),
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    short(group, head, hairStyle) {
      const outer = buildFittedHairOuterArc(head, 5.8);
      const xL = outer[0].x;
      const xEdgeR30 = +(50 + headHalfWidthAtY(head, 30.5) - 0.5).toFixed(2);
      const xEdgeL30 = +(50 - headHalfWidthAtY(head, 30.5) + 0.5).toFixed(2);
      const xMidR = +(50 + headHalfWidthAtY(head, 36) - 0.4).toFixed(2);
      const xMidL = +(50 - headHalfWidthAtY(head, 36) + 0.4).toFixed(2);
      const outerCmds = outer.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ");
      group.appendChild(
        svgEl("path", {
          d: `${outerCmds} Q${xMidR} 36 ${xEdgeR30} 30.5 Q50 27.5 ${xEdgeL30} 30.5 Q${xMidL} 36 ${xL} 44 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    crew(group, head, hairStyle) {
      const outer = buildFittedHairOuterArc(head, 9.2, -0.15);
      const xL = outer[0].x;
      const xEdgeR31 = +(50 + headHalfWidthAtY(head, 31) - 0.5).toFixed(2);
      const xEdgeL31 = +(50 - headHalfWidthAtY(head, 31) + 0.5).toFixed(2);
      const cmds = outer.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ");
      group.appendChild(
        svgEl("path", {
          d: `${cmds} L${xEdgeR31} 31 L58 26 L50 29 L43 26 L${xEdgeL31} 31 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    fade(group, head, hairStyle) {
      const top = +(headTopY(head) - 10).toFixed(2);
      const xL = +(50 - headHalfWidthAtY(head, 40)).toFixed(2);
      const xR = +(50 + headHalfWidthAtY(head, 40)).toFixed(2);
      const xBoxL = +(50 - headHalfWidthAtY(head, 31) - 1).toFixed(2);
      const xBoxR = +(50 + headHalfWidthAtY(head, 31) + 1).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 41 L${xBoxL} ${top} L${xBoxR} ${top} L${xR} 41 L${xR - 2} 31.5 L${xL + 2} 31.5 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    parted(group, head, hairStyle) {
      const outer = buildFittedHairOuterArc(head, 7.2, 0.55);
      const xL = outer[0].x;
      const xEdgeR31 = +(50 + headHalfWidthAtY(head, 31) - 0.5).toFixed(2);
      const xEdgeL30 = +(50 - headHalfWidthAtY(head, 30) + 0.5).toFixed(2);
      const xMidR = +(50 + headHalfWidthAtY(head, 36.5) - 0.4).toFixed(2);
      const xMidL = +(50 - headHalfWidthAtY(head, 36.5) + 0.4).toFixed(2);
      const outerCmds = outer.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ");
      group.appendChild(
        svgEl("path", {
          d:
            `${outerCmds} ` +
            `Q${xMidR} 36.5 ${xEdgeR31} 31 ` +
            `C${+(50 + headHalfWidthAtY(head, 31) * 0.65).toFixed(2)} 25.5 ` +
            `45 29.5 ` +
            `${xEdgeL30} 30 ` +
            `Q${xMidL} 36.5 ${xL} 44 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    curtains(group, head, hairStyle) {
      const outer = buildFittedHairOuterArc(head, 7.8);
      const xL = outer[0].x;
      const xR = outer[outer.length - 1].x;
      const top = headTopY(head);
      const cmds = outer.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ");
      group.appendChild(
        svgEl("path", {
          d: `${cmds} Q${xR - 5} 34 50 ${+(top + 2).toFixed(2)} Q${xL + 5} 34 ${xL} 44 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    single_curl(group, head, hairStyle) {
      const top = +(headTopY(head) + 0.5).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M50 ${top} C59 ${top - 7} 61 ${top + 9} 49 ${top + 11} C44 ${top + 11} 45 ${top + 6} 50 ${top + 6}`,
          fill: "none",
          stroke: hairStyle.fill,
          "stroke-width": 4.2,
          "stroke-linecap": "round",
          "data-part": "hair-front",
        })
      );
    },
    undercut(group, head, hairStyle) {
      const outer = buildFittedHairOuterArc(head, 8.5, 0.7);
      const xL = outer[0].x;
      const xR = outer[outer.length - 1].x;
      const cmds = outer.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ");
      group.appendChild(
        svgEl("path", {
          d: `${cmds} Q${xR - 4} 33 56 26 Q38 30 ${xL} 44 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    pompadour(group, head, hairStyle) {
      const w38 = headHalfWidthAtY(head, 38);
      const top = +(headTopY(head) - 14).toFixed(2);
      const xL = +(50 - w38).toFixed(2);
      const xR = +(50 + w38).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 40 C${xL - 3} ${top + 10} 38 ${top - 2} 58 ${top + 2} C74 ${top + 5} ${xR + 6} 24 ${xR} 38 C${xR - 6} 28 ${xL + 8} 29 ${xL} 40 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    mohawk(group, head, hairStyle) {
      const top = +(headTopY(head) - 15).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M43 30 L40 ${top + 7} L46 ${top + 4} L50 ${top} L54 ${top + 4} L60 ${top + 7} L57 30 Q50 28 43 30 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    spiky(group, head, hairStyle) {
      const w40 = headHalfWidthAtY(head, 40);
      const xL = +(50 - w40 - 0.5).toFixed(2);
      const xR = +(50 + w40 + 0.5).toFixed(2);
      const top = +(headTopY(head) - 12).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 41 L${xL + 2} ${top + 10} L33 ${top + 14} L41 ${top} L49 ${top + 12} L59 ${top - 1} L65 ${top + 14} L${xR - 2} ${top + 8} L${xR} 41 C${xR - 6} 31 62 28 50 28 C38 28 ${xL + 6} 31 ${xL} 41 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    shag(group, head, hairStyle) {
      const w40 = headHalfWidthAtY(head, 40);
      const xL = +(50 - w40 - 1).toFixed(2);
      const xR = +(50 + w40 + 1).toFixed(2);
      const top = +(headTopY(head) - 6).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 42 C${xL + 1} ${top + 6} 36 ${top} 50 ${top} C64 ${top} ${xR - 1} ${top + 6} ${xR} 42 L${xR - 8} 31 L58 34 L50 27 L42 34 L${xL + 8} 31 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    curly(group, head, hairStyle) {
      const w39 = headHalfWidthAtY(head, 39);
      const xL = +(50 - w39).toFixed(2);
      const xR = +(50 + w39).toFixed(2);
      const top = +(headTopY(head) - 5.5).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 39 C${xL + 1} 29 30 27 36 28 C41 24 47 24 51 28 C56 24 64 25 67 28.5 C73 27.5 ${xR - 1} 32 ${xR} 39 C${xR - 5} 26 63 ${top} 50 ${top} C37 ${top} ${xL + 5} 26 ${xL} 39 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    coily(group, head, hairStyle) {
      fittedHairCrownBand(group, head, hairStyle, 5.2, 29.5);
    },
    afro(group, head, hairStyle) {
      const w38 = headHalfWidthAtY(head, 38);
      const xL = +(50 - w38 - 1).toFixed(2);
      const xR = +(50 + w38 + 1).toFixed(2);
      const top = +(headTopY(head) - 3).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 38 Q50 ${top + 6} ${xR} 38 Q${xR - 6} ${top} 50 ${top} Q${xL + 6} ${top} ${xL} 38 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": Math.min(hairStyle.strokeWidth, 1.8),
          "data-part": "hair-front",
        })
      );
    },
    puff(group, head, hairStyle) {
      fittedHairCrownBand(group, head, hairStyle, 4.4, 28);
    },
    bob(group, head, hairStyle) {
      const w41 = headHalfWidthAtY(head, 41);
      const xL = +(50 - w41 - 0.5).toFixed(2);
      const xR = +(50 + w41 + 0.5).toFixed(2);
      const top = +(headTopY(head) - 6.5).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 41 C${xL + 1} ${top + 5} 35 ${top} 50 ${top} C65 ${top} ${xR - 1} ${top + 5} ${xR} 41 C${xR - 8} 30 59 28 50 28 C41 28 ${xL + 8} 30 ${xL} 41 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    hime(group, head, hairStyle) {
      const w41 = headHalfWidthAtY(head, 41);
      const xL = +(50 - w41 - 0.5).toFixed(2);
      const xR = +(50 + w41 + 0.5).toFixed(2);
      const top = +(headTopY(head) - 6).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 44 L${xL + 6} 44 L${xL + 6} 31 L${xR - 6} 31 L${xR - 6} 44 L${xR} 44 C${xR} ${top + 8} 66 ${top} 50 ${top} C34 ${top} ${xL} ${top + 8} ${xL} 44 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    long_straight(group, head, hairStyle) {
      HAIR_FRONT_RENDERERS.curtains(group, head, hairStyle);
    },
    long_wavy(group, head, hairStyle) {
      HAIR_FRONT_RENDERERS.parted(group, head, hairStyle);
    },
    bun(group, head, hairStyle) {
      HAIR_FRONT_RENDERERS.bob(group, head, hairStyle);
    },
    twin_buns(group, head, hairStyle) {
      HAIR_FRONT_RENDERERS.curtains(group, head, hairStyle);
    },
    high_ponytail(group, head, hairStyle) {
      HAIR_FRONT_RENDERERS.bob(group, head, hairStyle);
    },
    side_ponytail(group, head, hairStyle) {
      HAIR_FRONT_RENDERERS.parted(group, head, hairStyle);
    },
    pigtails(group, head, hairStyle) {
      HAIR_FRONT_RENDERERS.curtains(group, head, hairStyle);
    },
    braids(group, head, hairStyle) {
      fittedHairCrownBand(group, head, hairStyle, 4.6, 28.5);
    },
    twin_braids(group, head, hairStyle) {
      HAIR_FRONT_RENDERERS.curtains(group, head, hairStyle);
    },
    locs(group, head, hairStyle) {
      fittedHairCrownBand(group, head, hairStyle, 5.4, 29);
    },
  };

  const EYEWEAR_RENDERERS = {
    none() {},
    round_glasses(group, head, ink) {
      const edgeW = headHalfWidthAtY(head, 49);
      const xL = +(50 - edgeW).toFixed(2);
      const xR = +(50 + edgeW).toFixed(2);
      for (const cx of [38.5, 61.5]) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy: 50,
            r: 8.5,
            fill: "rgba(255,255,255,0.16)",
            stroke: ink,
            "stroke-width": 2.5,
            "data-part": "eyewear",
          })
        );
      }
      group.appendChild(
        svgEl("path", {
          d: `M47 50 Q50 48 53 50 M${xL} 49 L30 50 M70 50 L${xR} 49`,
          fill: "none",
          stroke: ink,
          "stroke-width": 2.3,
          "stroke-linecap": "round",
        })
      );
    },
    sunglasses(group, head, ink) {
      const edgeW = headHalfWidthAtY(head, 47.5);
      const xL = +(50 - edgeW).toFixed(2);
      const xR = +(50 + edgeW).toFixed(2);
      for (const x of [29.5, 53]) {
        group.appendChild(
          svgEl("rect", {
            x,
            y: 43,
            width: 17.5,
            height: 12.5,
            rx: 4,
            fill: "#161922",
            stroke: ink,
            "stroke-width": 2.3,
            "data-part": "eyewear",
          })
        );
        group.appendChild(
          svgEl("path", {
            d: `M${x + 3.5} 46 L${x + 7.5} 52.5`,
            stroke: "rgba(255,255,255,0.45)",
            "stroke-width": 1.6,
            "stroke-linecap": "round",
          })
        );
      }
      group.appendChild(
        svgEl("path", {
          d: `M47 47.5 L53 47.5 M${xL} 47.5 L29.5 47.5 M70.5 47.5 L${xR} 47.5`,
          fill: "none",
          stroke: ink,
          "stroke-width": 2.4,
          "stroke-linecap": "round",
        })
      );
    },
    square_glasses(group, head, ink) {
      const edgeW = headHalfWidthAtY(head, 48);
      const xL = +(50 - edgeW).toFixed(2);
      const xR = +(50 + edgeW).toFixed(2);
      for (const x of [29.5, 53]) {
        group.appendChild(
          svgEl("rect", {
            x,
            y: 43.2,
            width: 17.5,
            height: 13.2,
            rx: 2,
            fill: "rgba(255,255,255,0.14)",
            stroke: ink,
            "stroke-width": 2.7,
            "data-part": "eyewear",
          })
        );
      }
      group.appendChild(
        svgEl("path", {
          d: `M47 48 L53 48 M${xL} 48 L29.5 48 M70.5 48 L${xR} 48`,
          fill: "none",
          stroke: ink,
          "stroke-width": 2.4,
        })
      );
    },
    cat_eye(group, head, ink) {
      const edgeW = headHalfWidthAtY(head, 47);
      const xL = +(50 - edgeW).toFixed(2);
      const xR = +(50 + edgeW).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: "M27.5 43.5 L47 46 Q46.5 56 38 56 Q29.5 56 27.5 43.5 Z",
          fill: "rgba(244, 63, 94, 0.22)",
          stroke: "#be123c",
          "stroke-width": 2.6,
          "stroke-linejoin": "round",
          "data-part": "eyewear",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M72.5 43.5 L53 46 Q53.5 56 62 56 Q70.5 56 72.5 43.5 Z",
          fill: "rgba(244, 63, 94, 0.22)",
          stroke: "#be123c",
          "stroke-width": 2.6,
          "stroke-linejoin": "round",
          "data-part": "eyewear",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: `M47 47 Q50 45.5 53 47 M${xL} 46 L28.5 45 M71.5 45 L${xR} 46`,
          fill: "none",
          stroke: ink,
          "stroke-width": 2.1,
        })
      );
    },
    aviators(group, head) {
      const edgeW = headHalfWidthAtY(head, 47);
      const xL = +(50 - edgeW).toFixed(2);
      const xR = +(50 + edgeW).toFixed(2);
      for (const [cx, sign] of [
        [38.5, -1],
        [61.5, 1],
      ]) {
        group.appendChild(
          svgEl("path", {
            d: `M${cx - 8.5} 44.5 Q${cx} 43 ${cx + 8.5} 44.5 Q${cx + 8.5} 56.5 ${cx + sign * 2} 57.5 Q${cx - 8.5} 56.5 ${cx - 8.5} 44.5 Z`,
            fill: "rgba(30, 41, 59, 0.78)",
            stroke: "#ca8a04",
            "stroke-width": 2.2,
            "data-part": "eyewear",
          })
        );
      }
      group.appendChild(
        svgEl("path", {
          d: `M47 44.8 L53 44.8 M47 47.5 Q50 46 53 47.5 M${xL} 46 L30 45.5 M70 45.5 L${xR} 46`,
          fill: "none",
          stroke: "#ca8a04",
          "stroke-width": 2.0,
        })
      );
    },
    star_shades(group, _head, ink) {
      for (const cx of [38.5, 61.5]) {
        group.appendChild(
          svgEl("path", {
            d:
              `M${cx} 39 L${cx + 2.8} 45.5 L${cx + 9.5} 46 L${cx + 4.4} 50.5 ` +
              `L${cx + 6.2} 57 L${cx} 53.5 L${cx - 6.2} 57 L${cx - 4.4} 50.5 ` +
              `L${cx - 9.5} 46 L${cx - 2.8} 45.5 Z`,
            fill: "#fbbf24",
            stroke: ink,
            "stroke-width": 2.0,
            "stroke-linejoin": "round",
            "data-part": "eyewear",
          })
        );
      }
      group.appendChild(svgEl("path", { d: "M47 48 L53 48", stroke: ink, "stroke-width": 2.3 }));
    },
    heart_shades(group, head, ink) {
      const edgeW = headHalfWidthAtY(head, 47);
      const xL = +(50 - edgeW).toFixed(2);
      const xR = +(50 + edgeW).toFixed(2);
      for (const cx of [38.5, 61.5]) {
        group.appendChild(
          svgEl("path", {
            d: `M${cx} 57.5 C${cx - 10} 52 ${cx - 10} 42.5 ${cx - 4.2} 42.5 C${cx - 1.5} 42.5 ${cx} 44.5 ${cx} 46 C${cx} 44.5 ${cx + 1.5} 42.5 ${cx + 4.2} 42.5 C${cx + 10} 42.5 ${cx + 10} 52 ${cx} 57.5 Z`,
            fill: "#ef4444",
            stroke: ink,
            "stroke-width": 2.0,
            "stroke-linejoin": "round",
            "data-part": "eyewear",
          })
        );
      }
      group.appendChild(
        svgEl("path", {
          d: `M47 47 L53 47 M${xL} 47 L29.5 47 M70.5 47 L${xR} 47`,
          fill: "none",
          stroke: ink,
          "stroke-width": 2.2,
        })
      );
    },
    visor(group, head, ink) {
      const edgeW = headHalfWidthAtY(head, 48);
      const xL = +(50 - edgeW).toFixed(2);
      const xR = +(50 + edgeW).toFixed(2);
      group.appendChild(
        svgEl("rect", {
          x: 27,
          y: 43,
          width: 46,
          height: 12,
          rx: 5,
          fill: "#06b6d4",
          stroke: ink,
          "stroke-width": 2.4,
          "data-part": "eyewear",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: `M33 46.5 L50 46.5 M${xL} 48 L27 48 M73 48 L${xR} 48`,
          fill: "none",
          stroke: "#ecfeff",
          "stroke-width": 2.0,
          "stroke-linecap": "round",
        })
      );
    },
    monocle(group, head) {
      const edgeR = +(50 + headHalfWidthAtY(head, 56)).toFixed(2);
      group.appendChild(
        svgEl("circle", {
          cx: 61,
          cy: 50,
          r: 8.6,
          fill: "rgba(255,255,255,0.18)",
          stroke: "#ca8a04",
          "stroke-width": 2.5,
          "data-part": "eyewear",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: `M69.5 52 Q${edgeR - 1} 62 67 74`,
          fill: "none",
          stroke: "#ca8a04",
          "stroke-width": 1.8,
          "stroke-dasharray": "2 2",
        })
      );
    },
    goggles(group, head, ink) {
      const edgeW = headHalfWidthAtY(head, 49);
      const xL = +(50 - edgeW).toFixed(2);
      const xR = +(50 + edgeW).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 49 L73 49 M27 49 L${xR} 49`,
          stroke: "#78350f",
          "stroke-width": 4.2,
        })
      );
      for (const cx of [38.5, 61.5]) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy: 49.5,
            r: 9.2,
            fill: "#38bdf8",
            stroke: "#ca8a04",
            "stroke-width": 3.0,
            "data-part": "eyewear",
          })
        );
        group.appendChild(
          svgEl("circle", { cx: cx - 2.6, cy: 46.8, r: 2.2, fill: "rgba(255,255,255,0.65)" })
        );
      }
      group.appendChild(svgEl("path", { d: "M47.5 49.5 L52.5 49.5", stroke: ink, "stroke-width": 2.6 }));
    },
    eyepatch(group, head, ink) {
      const xL = +(50 - headHalfWidthAtY(head, 36)).toFixed(2);
      const xR = +(50 + headHalfWidthAtY(head, 56)).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 35.5 L${xR} 56`,
          stroke: ink,
          "stroke-width": 2.6,
          "stroke-linecap": "round",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M53 44.5 Q61 42.5 69 44.5 Q69.5 56 61 56 Q52.5 56 53 44.5 Z",
          fill: "#111827",
          stroke: ink,
          "stroke-width": 2.2,
          "data-part": "eyewear",
        })
      );
    },
    shutter_shades(group, head, ink) {
      const edgeW = headHalfWidthAtY(head, 48);
      const xL = +(50 - edgeW).toFixed(2);
      const xR = +(50 + edgeW).toFixed(2);
      for (const x of [29.5, 53]) {
        group.appendChild(
          svgEl("rect", {
            x,
            y: 43.5,
            width: 17.5,
            height: 11.5,
            rx: 2.5,
            fill: "#f8fafc",
            stroke: ink,
            "stroke-width": 2.3,
            "data-part": "eyewear",
          })
        );
        group.appendChild(
          svgEl("path", {
            d: `M${x + 1.5} 47 L${x + 16} 47 M${x + 1.5} 50.8 L${x + 16} 50.8`,
            stroke: "#0284c7",
            "stroke-width": 2.0,
          })
        );
      }
      group.appendChild(
        svgEl("path", {
          d: `M47 47.5 L53 47.5 M${xL} 47.5 L29.5 47.5 M70.5 47.5 L${xR} 47.5`,
          stroke: ink,
          "stroke-width": 2.2,
        })
      );
    },
    half_rim(group, head, ink) {
      const edgeW = headHalfWidthAtY(head, 50);
      const xL = +(50 - edgeW).toFixed(2);
      const xR = +(50 + edgeW).toFixed(2);
      for (const x of [30, 53]) {
        group.appendChild(
          svgEl("path", {
            d: `M${x} 50 L${x + 17} 50 Q${x + 17} 57.5 ${x + 8.5} 57.5 Q${x} 57.5 ${x} 50 Z`,
            fill: "rgba(255,255,255,0.22)",
            stroke: ink,
            "stroke-width": 2.3,
            "data-part": "eyewear",
          })
        );
      }
      group.appendChild(
        svgEl("path", {
          d: `M47 50.5 L53 50.5 M${xL} 50.5 L30 50.5 M70 50.5 L${xR} 50.5`,
          stroke: ink,
          "stroke-width": 2.1,
        })
      );
    },
    kamina(group, _head, ink) {
      group.appendChild(
        svgEl("path", {
          d: "M19 40 L50 47.5 L81 40 L67.5 56 L50 51.5 L32.5 56 Z",
          fill: "#f97316",
          stroke: ink,
          "stroke-width": 2.3,
          "stroke-linejoin": "round",
          "data-part": "eyewear",
        })
      );
    },
  };

  const HEADWEAR_RENDERERS = {
    none() {},
    headband(group, head, hair) {
      const hairPad = hair === "none" ? 0 : hair === "curly" ? 3.2 : 2.1;
      const wBot = headHalfWidthAtY(head, 32.5) + hairPad;
      const wTop = headHalfWidthAtY(head, 27.5) + hairPad;
      const xBotL = +(50 - wBot).toFixed(2);
      const xBotR = +(50 + wBot).toFixed(2);
      const xTopL = +(50 - wTop).toFixed(2);
      const xTopR = +(50 + wTop).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xBotL} 32.5 Q50 28.5 ${xBotR} 32.5 L${xTopR} 27.5 Q50 23.5 ${xTopL} 27.5 Z`,
          fill: "#3366cc",
          stroke: "#1f2328",
          "stroke-width": 2.1,
          "stroke-linejoin": "round",
          "data-part": "headband",
        })
      );
    },
    cap(group, head) {
      const halfCap = +Math.max(19.5, headHalfWidthAtY(head, 30.5) + 1.8).toFixed(2);
      const xL = +(50 - halfCap).toFixed(2);
      const xR = +(50 + halfCap).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 30.5 C${+(xL + 1).toFixed(2)} 12 39 7.5 50 7.5 C61 7.5 ${+(xR - 1).toFixed(2)} 12 ${xR} 30.5 Q50 27.5 ${xL} 30.5 Z`,
          fill: "#2563eb",
          stroke: "#172554",
          "stroke-width": 2.2,
          "stroke-linejoin": "round",
          "data-part": "cap-crown",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: `M${+(xL - 1.5).toFixed(2)} 30.5 Q50 25 ${+(xR + 8.5).toFixed(2)} 31.5 Q${+(50 + 14).toFixed(2)} 33.8 50 32 Q${+(50 - 14).toFixed(2)} 32.2 ${+(xL - 1.5).toFixed(2)} 30.5 Z`,
          fill: "#1d4ed8",
          stroke: "#172554",
          "stroke-width": 2.1,
          "stroke-linejoin": "round",
          "data-part": "cap-brim",
        })
      );
    },
    backwards_cap(group, head) {
      const halfCap = +Math.max(19.5, headHalfWidthAtY(head, 30.5) + 1.8).toFixed(2);
      const xL = +(50 - halfCap).toFixed(2);
      const xR = +(50 + halfCap).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL - 9} 30 Q${xL} 25 ${xL + 3} 30 L${xL + 2} 33 Z`,
          fill: "#b91c1c",
          stroke: "#1f2328",
          "stroke-width": 2.0,
          "stroke-linejoin": "round",
          "data-part": "headwear",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 30.5 C${+(xL + 1).toFixed(2)} 12 39 7.5 50 7.5 C61 7.5 ${+(xR - 1).toFixed(2)} 12 ${xR} 30.5 Q50 27.5 ${xL} 30.5 Z`,
          fill: "#dc2626",
          stroke: "#1f2328",
          "stroke-width": 2.2,
          "stroke-linejoin": "round",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M42 29 A8 5 0 0 1 58 29 Z",
          fill: "#fee2e2",
          stroke: "#1f2328",
          "stroke-width": 1.6,
        })
      );
    },
    snapback(group, head) {
      const halfCap = +Math.max(20, headHalfWidthAtY(head, 31) + 2).toFixed(2);
      const xL = +(50 - halfCap).toFixed(2);
      const xR = +(50 + halfCap).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 31 C${xL + 1} 11 38 7 50 7 C62 7 ${xR - 1} 11 ${xR} 31 Z`,
          fill: "#7c3aed",
          stroke: "#1f2328",
          "stroke-width": 2.2,
          "data-part": "headwear",
        })
      );
      group.appendChild(
        svgEl("rect", {
          x: xL - 2,
          y: 28,
          width: halfCap * 2 + 11,
          height: 5.5,
          rx: 2.5,
          fill: "#eab308",
          stroke: "#1f2328",
          "stroke-width": 2.0,
        })
      );
    },
    beanie(group, head) {
      const halfW = +Math.max(20, headHalfWidthAtY(head, 31) + 2.2).toFixed(2);
      const xL = +(50 - halfW).toFixed(2);
      const xR = +(50 + halfW).toFixed(2);
      group.appendChild(
        svgEl("circle", {
          cx: 50,
          cy: 9.5,
          r: 5.5,
          fill: "#d1fae5",
          stroke: "#1f2328",
          "stroke-width": 2.0,
        })
      );
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 28 C${xL + 2} 12 39 10 50 10 C61 10 ${xR - 2} 12 ${xR} 28 Z`,
          fill: "#0f766e",
          stroke: "#1f2328",
          "stroke-width": 2.2,
          "data-part": "headwear",
        })
      );
      group.appendChild(
        svgEl("rect", {
          x: xL - 1,
          y: 25,
          width: halfW * 2 + 2,
          height: 7.5,
          rx: 3.5,
          fill: "#14b8a6",
          stroke: "#1f2328",
          "stroke-width": 2.1,
        })
      );
    },
    crown(group, head) {
      const base = +(headTopY(head) + 3.5).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M32 ${base} L30 ${base - 14} L40 ${base - 6} L50 ${base - 18} L60 ${base - 6} L70 ${base - 14} L68 ${base} Q50 ${base + 2} 32 ${base} Z`,
          fill: "#fbbf24",
          stroke: "#1f2328",
          "stroke-width": 2.2,
          "stroke-linejoin": "round",
          "data-part": "headwear",
        })
      );
      group.appendChild(svgEl("circle", { cx: 50, cy: base - 4.5, r: 2.3, fill: "#ef4444" }));
    },
    halo(group, head) {
      const cy = +(Math.max(8, headTopY(head) - 10)).toFixed(2);
      group.appendChild(
        svgEl("ellipse", {
          cx: 50,
          cy,
          rx: 18,
          ry: 5.2,
          fill: "none",
          stroke: "#ca8a04",
          "stroke-width": 5.5,
          "data-part": "headwear",
        })
      );
      group.appendChild(
        svgEl("ellipse", {
          cx: 50,
          cy,
          rx: 18,
          ry: 5.2,
          fill: "none",
          stroke: "#fde047",
          "stroke-width": 3.0,
        })
      );
    },
    horns(group, head) {
      const w32 = Math.max(18, headHalfWidthAtY(head, 32) * 0.72);
      for (const dir of [-1, 1]) {
        const bx = +(50 + dir * w32).toFixed(2);
        const by = 29;
        group.appendChild(
          svgEl("path", {
            d: `M${bx - dir * 3} ${by} Q${bx + dir * 7} ${by - 6} ${bx + dir * 5} ${by - 17} Q${bx + dir * 2} ${by - 8} ${bx + dir * 4} ${by + 1} Z`,
            fill: "#dc2626",
            stroke: "#1f2328",
            "stroke-width": 2.1,
            "stroke-linejoin": "round",
            "data-part": "headwear",
          })
        );
      }
    },
    cat_ears(group, head) {
      const top = +(headTopY(head) + 2).toFixed(2);
      for (const dir of [-1, 1]) {
        const cx = 50 + dir * 18;
        group.appendChild(
          svgEl("path", {
            d: `M${cx - dir * 6} ${top + 2} L${cx + dir * 5} ${top - 15} L${cx + dir * 9} ${top + 5} Z`,
            fill: "#334155",
            stroke: "#1f2328",
            "stroke-width": 2.1,
            "stroke-linejoin": "round",
            "data-part": "headwear",
          })
        );
        group.appendChild(
          svgEl("path", {
            d: `M${cx - dir * 2.5} ${top + 1.5} L${cx + dir * 4} ${top - 9} L${cx + dir * 6} ${top + 3} Z`,
            fill: "#f9a8d4",
          })
        );
      }
    },
    bunny_ears(group, head) {
      const base = +(headTopY(head) + 2.5).toFixed(2);
      for (const [cx, rot] of [
        [41, -10],
        [59, 10],
      ]) {
        group.appendChild(
          svgEl("ellipse", {
            cx,
            cy: base - 12,
            rx: 5.5,
            ry: 13.5,
            transform: `rotate(${rot} ${cx} ${base - 12})`,
            fill: "#f8fafc",
            stroke: "#1f2328",
            "stroke-width": 2.1,
            "data-part": "headwear",
          })
        );
        group.appendChild(
          svgEl("ellipse", {
            cx,
            cy: base - 12,
            rx: 2.6,
            ry: 8.5,
            transform: `rotate(${rot} ${cx} ${base - 12})`,
            fill: "#fbcfe8",
          })
        );
      }
    },
    bow(group, head) {
      const bx = +(50 - Math.max(15, headHalfWidthAtY(head, 30)) + 2).toFixed(2);
      const by = 24;
      group.appendChild(
        svgEl("path", {
          d: `M${bx} ${by} L${bx - 9} ${by - 6} L${bx - 8} ${by + 6} Z M${bx} ${by} L${bx + 9} ${by - 6} L${bx + 8} ${by + 6} Z`,
          fill: "#ec4899",
          stroke: "#1f2328",
          "stroke-width": 2.0,
          "stroke-linejoin": "round",
          "data-part": "headwear",
        })
      );
      group.appendChild(
        svgEl("circle", { cx: bx, cy: by, r: 3.0, fill: "#be185d", stroke: "#1f2328", "stroke-width": 1.6 })
      );
    },
    headphones(group, head) {
      const w52 = headHalfWidthAtY(head, 52);
      const xL = +(50 - w52 - 1).toFixed(2);
      const xR = +(50 + w52 + 1).toFixed(2);
      const top = +(Math.max(8, headTopY(head) - 6)).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 50 C${xL} ${top} ${xR} ${top} ${xR} 50`,
          fill: "none",
          stroke: "#334155",
          "stroke-width": 4.2,
          "stroke-linecap": "round",
          "data-part": "headwear",
        })
      );
      for (const cx of [xL, xR]) {
        group.appendChild(
          svgEl("rect", {
            x: cx - 4.2,
            y: 44,
            width: 8.4,
            height: 17,
            rx: 4,
            fill: "#ef4444",
            stroke: "#1f2328",
            "stroke-width": 2.1,
          })
        );
      }
    },
    turban(group, head) {
      const halfW = +Math.max(22, headHalfWidthAtY(head, 33) + 4).toFixed(2);
      const xL = +(50 - halfW).toFixed(2);
      const xR = +(50 + halfW).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 33 C${xL - 3} 14 35 8 50 11 C65 8 ${xR + 3} 14 ${xR} 33 Q50 28 ${xL} 33 Z`,
          fill: "#f59e0b",
          stroke: "#1f2328",
          "stroke-width": 2.2,
          "data-part": "headwear",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: `M${xL + 3} 25 Q50 17 ${xR - 3} 25`,
          fill: "none",
          stroke: "#b45309",
          "stroke-width": 2.1,
        })
      );
      group.appendChild(svgEl("circle", { cx: 50, cy: 24, r: 3.5, fill: "#dc2626", stroke: "#1f2328", "stroke-width": 1.6 }));
    },
    hijab(group, head) {
      const w32 = headHalfWidthAtY(head, 32);
      const w54 = headHalfWidthAtY(head, 54);
      const chin = headChinY(head);
      const top = +(headTopY(head) - 6).toFixed(2);
      const outW = Math.max(w54 + 9, 34);
      const dOuter =
        `M${50 - outW} 56 C${50 - outW} ${top + 8} 34 ${top} 50 ${top} ` +
        `C66 ${top} ${50 + outW} ${top + 8} ${50 + outW} 56 ` +
        `L${50 + outW + 4} 99 L${50 - outW - 4} 99 Z`;
      const dInner =
        `M${50 - w32 + 0.5} 33 Q50 28.5 ${50 + w32 - 0.5} 33 ` +
        `Q${50 + w54 + 0.5} 54 50 ${chin + 0.5} ` +
        `Q${50 - w54 - 0.5} 54 ${50 - w32 + 0.5} 33 Z`;
      group.appendChild(
        svgEl("path", {
          d: `${dOuter} ${dInner}`,
          fill: "#0284c7",
          "fill-rule": "evenodd",
          stroke: "#1f2328",
          "stroke-width": 2.2,
          "stroke-linejoin": "round",
          "data-part": "headwear",
        })
      );
    },
    witch_hat(group, head) {
      const halfW = +Math.max(25, headHalfWidthAtY(head, 30) + 12).toFixed(2);
      group.appendChild(
        svgEl("ellipse", {
          cx: 50,
          cy: 30,
          rx: halfW,
          ry: 5.5,
          fill: "#4c1d95",
          stroke: "#1f2328",
          "stroke-width": 2.1,
          "data-part": "headwear",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M34 29 L46 6 L64 4 L66 29 Z",
          fill: "#5b21b6",
          stroke: "#1f2328",
          "stroke-width": 2.1,
          "stroke-linejoin": "round",
        })
      );
      group.appendChild(svgEl("path", { d: "M35.5 25.5 L64.5 25.5", stroke: "#fbbf24", "stroke-width": 3.2 }));
    },
    top_hat(group, head) {
      const halfW = +Math.max(24, headHalfWidthAtY(head, 30) + 9).toFixed(2);
      group.appendChild(
        svgEl("ellipse", {
          cx: 50,
          cy: 30,
          rx: halfW,
          ry: 4.5,
          fill: "#111827",
          stroke: "#1f2328",
          "stroke-width": 2.0,
          "data-part": "headwear",
        })
      );
      group.appendChild(
        svgEl("rect", {
          x: 34,
          y: 7,
          width: 32,
          height: 23,
          rx: 2,
          fill: "#1f2937",
          stroke: "#111827",
          "stroke-width": 2.1,
        })
      );
      group.appendChild(svgEl("rect", { x: 34.5, y: 24, width: 31, height: 4.2, fill: "#dc2626" }));
    },
    fedora(group, head) {
      const halfW = +Math.max(24, headHalfWidthAtY(head, 30) + 10).toFixed(2);
      group.appendChild(
        svgEl("ellipse", {
          cx: 50,
          cy: 30,
          rx: halfW,
          ry: 4.6,
          fill: "#a16207",
          stroke: "#1f2328",
          "stroke-width": 2.0,
          "data-part": "headwear",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: "M33 29 L38 11 L50 14 L62 11 L67 29 Z",
          fill: "#ca8a04",
          stroke: "#1f2328",
          "stroke-width": 2.1,
          "stroke-linejoin": "round",
        })
      );
      group.appendChild(svgEl("rect", { x: 34, y: 24, width: 32, height: 3.8, fill: "#451a03" }));
    },
    beret(group, head) {
      const halfW = +Math.max(21, headHalfWidthAtY(head, 30.5) + 3).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: "M49 9 L51 14",
          stroke: "#1f2328",
          "stroke-width": 2.6,
          "stroke-linecap": "round",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: `M${50 - halfW} 30.5 C${50 - halfW - 6} 16 36 12 52 13 C67 14 ${50 + halfW + 4} 19 ${50 + halfW} 30.5 Z`,
          fill: "#be123c",
          stroke: "#1f2328",
          "stroke-width": 2.2,
          "data-part": "headwear",
        })
      );
    },
    party_hat(group, head) {
      const base = +(headTopY(head) + 3).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `M39 ${base} L50 ${base - 22} L61 ${base} Z`,
          fill: "#3b82f6",
          stroke: "#1f2328",
          "stroke-width": 2.1,
          "stroke-linejoin": "round",
          "data-part": "headwear",
        })
      );
      group.appendChild(svgEl("path", { d: `M43 ${base - 7} L57 ${base - 7}`, stroke: "#fde047", "stroke-width": 2.8 }));
      group.appendChild(svgEl("circle", { cx: 50, cy: base - 22, r: 3.8, fill: "#fde047", stroke: "#1f2328", "stroke-width": 1.7 }));
    },
    viking(group, head) {
      const halfW = +Math.max(20, headHalfWidthAtY(head, 30.5) + 2).toFixed(2);
      const xL = +(50 - halfW).toFixed(2);
      const xR = +(50 + halfW).toFixed(2);
      for (const dir of [-1, 1]) {
        const bx = 50 + dir * (halfW - 1);
        group.appendChild(
          svgEl("path", {
            d: `M${bx} 24 Q${bx + dir * 13} 22 ${bx + dir * 11} 7 Q${bx + dir * 6} 16 ${bx - dir * 1} 18 Z`,
            fill: "#fef3c7",
            stroke: "#1f2328",
            "stroke-width": 2.0,
            "stroke-linejoin": "round",
          })
        );
      }
      group.appendChild(
        svgEl("path", {
          d: `M${xL} 30.5 C${xL + 2} 12 39 9 50 9 C61 9 ${xR - 2} 12 ${xR} 30.5 Z`,
          fill: "#94a3b8",
          stroke: "#1f2328",
          "stroke-width": 2.2,
          "data-part": "headwear",
        })
      );
      group.appendChild(
        svgEl("rect", {
          x: xL - 1,
          y: 26.5,
          width: halfW * 2 + 2,
          height: 5.5,
          rx: 2,
          fill: "#ca8a04",
          stroke: "#1f2328",
          "stroke-width": 1.9,
        })
      );
    },
  };

  const EARRINGS_RENDERERS = {
    none() {},
    studs(group, head) {
      const earX = headHalfWidthAtY(head, 54);
      for (const cx of [+(50 - earX - 1.5).toFixed(2), +(50 + earX + 1.5).toFixed(2)]) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy: 59.5,
            r: 2.8,
            fill: "#fbbf24",
            stroke: "#1f2328",
            "stroke-width": 1.8,
            "data-part": "earrings",
          })
        );
      }
    },
    hoops(group, head) {
      const earX = headHalfWidthAtY(head, 54);
      for (const cx of [+(50 - earX - 1.6).toFixed(2), +(50 + earX + 1.6).toFixed(2)]) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy: 61.5,
            r: 4.4,
            fill: "none",
            stroke: "#f59e0b",
            "stroke-width": 2.4,
            "data-part": "earrings",
          })
        );
      }
    },
    drops(group, head) {
      const earX = headHalfWidthAtY(head, 54);
      for (const cx of [+(50 - earX - 1.6).toFixed(2), +(50 + earX + 1.6).toFixed(2)]) {
        group.appendChild(svgEl("path", { d: `M${cx} 58 L${cx} 62`, stroke: "#1f2328", "stroke-width": 1.6 }));
        group.appendChild(
          svgEl("ellipse", {
            cx,
            cy: 64.5,
            rx: 2.8,
            ry: 3.8,
            fill: "#f8fafc",
            stroke: "#1f2328",
            "stroke-width": 1.7,
            "data-part": "earrings",
          })
        );
      }
    },
    stars(group, head) {
      const earX = headHalfWidthAtY(head, 54);
      for (const cx of [+(50 - earX - 1.6).toFixed(2), +(50 + earX + 1.6).toFixed(2)]) {
        group.appendChild(
          svgEl("path", {
            d: `M${cx} 57.5 L${cx + 1.4} 61 L${cx + 4.8} 62 L${cx + 1.4} 63 L${cx} 66.5 L${cx - 1.4} 63 L${cx - 4.8} 62 L${cx - 1.4} 61 Z`,
            fill: "#fde047",
            stroke: "#1f2328",
            "stroke-width": 1.5,
            "data-part": "earrings",
          })
        );
      }
    },
    hearts(group, head) {
      const earX = headHalfWidthAtY(head, 54);
      for (const cx of [+(50 - earX - 1.6).toFixed(2), +(50 + earX + 1.6).toFixed(2)]) {
        group.appendChild(
          svgEl("path", {
            d: `M${cx} 66.5 C${cx - 4.5} 64 ${cx - 4.5} 59.5 ${cx - 2} 59.5 C${cx - 0.8} 59.5 ${cx} 60.5 ${cx} 61.2 C${cx} 60.5 ${cx + 0.8} 59.5 ${cx + 2} 59.5 C${cx + 4.5} 59.5 ${cx + 4.5} 64 ${cx} 66.5 Z`,
            fill: "#ef4444",
            stroke: "#1f2328",
            "stroke-width": 1.5,
            "data-part": "earrings",
          })
        );
      }
    },
    gauges(group, head) {
      const earX = headHalfWidthAtY(head, 54);
      for (const cx of [+(50 - earX - 1.2).toFixed(2), +(50 + earX + 1.2).toFixed(2)]) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy: 58.5,
            r: 3.6,
            fill: "#111827",
            stroke: "#14b8a6",
            "stroke-width": 1.8,
            "data-part": "earrings",
          })
        );
      }
    },
  };

  const FACIAL_HAIR_RENDERERS = {
    none() {},
    handlebar(group, _head, hairStyle) {
      group.appendChild(
        svgEl("path", {
          d:
            "M50 61.8 C45 58 39 58.2 35.5 60.8 C33.5 62.2 31.8 60.5 33.2 58.2 " +
            "C34.2 56.8 36.2 57.6 35.6 59 C39.5 56.5 46 56.8 50 59.8 " +
            "C54 56.8 60.5 56.5 64.4 59 C63.8 57.6 65.8 56.8 66.8 58.2 " +
            "C68.2 60.5 66.5 62.2 64.5 60.8 C61 58.2 55 58 50 61.8 Z",
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": 1.5,
          "stroke-linejoin": "round",
          "data-part": "facial-hair",
        })
      );
    },
    walrus(group, _head, hairStyle) {
      group.appendChild(
        svgEl("path", {
          d:
            "M50 58 C42 57.6 34.5 59.5 34.5 64 C34.5 65.8 37.5 65.6 40 64 " +
            "Q45 62.2 50 62.8 Q55 62.2 60 64 C62.5 65.6 65.5 65.8 65.5 64 " +
            "C65.5 59.5 58 57.6 50 58 Z",
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": 1.6,
          "stroke-linejoin": "round",
          "data-part": "facial-hair",
        })
      );
    },
    chevron(group, _head, hairStyle) {
      group.appendChild(
        svgEl("path", {
          d: "M38 63 L41.5 58.8 L58.5 58.8 L62 63 Q50 61.5 38 63 Z",
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": 1.6,
          "stroke-linejoin": "round",
          "data-part": "facial-hair",
        })
      );
    },
    pencil(group, _head, hairStyle) {
      group.appendChild(
        svgEl("path", {
          d: "M38.5 62 Q44 59.2 50 61.2 Q56 59.2 61.5 62",
          fill: "none",
          stroke: hairStyle.fill,
          "stroke-width": 2.4,
          "stroke-linecap": "round",
          "data-part": "facial-hair",
        })
      );
    },
    dali(group, _head, hairStyle) {
      group.appendChild(
        svgEl("path", {
          d: "M50 61 Q41 61 36 58 Q32 55 31 50.5 M50 61 Q59 61 64 58 Q68 55 69 50.5",
          fill: "none",
          stroke: hairStyle.fill,
          "stroke-width": 2.6,
          "stroke-linecap": "round",
          "data-part": "facial-hair",
        })
      );
    },
    soul_patch(group, _head, hairStyle) {
      group.appendChild(
        svgEl("path", {
          d: "M46.5 75.5 L53.5 75.5 L50 80.5 Z",
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": 1.5,
          "stroke-linejoin": "round",
          "data-part": "facial-hair",
        })
      );
    },
    goatee(group, head, hairStyle) {
      const chinY = headChinY(head) + 0.5;
      group.appendChild(
        svgEl("path", {
          d: `M41.5 75.5 Q50 74.2 58.5 75.5 C58.8 ${+(chinY - 2).toFixed(2)} 54.8 ${+(chinY + 1.8).toFixed(2)} 50 ${+(chinY + 1.8).toFixed(2)} C45.2 ${+(chinY + 1.8).toFixed(2)} 41.2 ${+(chinY - 2).toFixed(2)} 41.5 75.5 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": 1.7,
          "stroke-linejoin": "round",
          "data-part": "facial-hair",
        })
      );
    },
    anchor(group, head, hairStyle) {
      FACIAL_HAIR_RENDERERS.goatee(group, head, hairStyle);
    },
    chinstrap(group, head, hairStyle) {
      const outer = headLowerPerimeter(head, 50, 1.4, 28);
      const cmds = outer.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ");
      group.appendChild(
        svgEl("path", {
          d: cmds,
          fill: "none",
          stroke: hairStyle.fill,
          "stroke-width": 4.4,
          "stroke-linecap": "round",
          "stroke-linejoin": "round",
          "data-part": "facial-hair",
        })
      );
    },
    mutton_chops(group, head, hairStyle) {
      const outer = headLowerPerimeter(head, 50, 1.6, 28);
      const rightSide = outer.slice(0, 7);
      const leftSide = outer.slice(21);
      const rCmds = rightSide.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ");
      const lCmds = leftSide.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ");
      const rxTop = +(50 + headHalfWidthAtY(head, 50) - 7).toFixed(2);
      const lxTop = +(50 - headHalfWidthAtY(head, 50) + 7).toFixed(2);
      group.appendChild(
        svgEl("path", {
          d: `${rCmds} Q${rxTop + 1} 68 ${rxTop} 50 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": 1.8,
          "stroke-linejoin": "round",
          "data-part": "facial-hair",
        })
      );
      group.appendChild(
        svgEl("path", {
          d: `${lCmds} Q${lxTop - 1} 68 ${lxTop} 50 Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": 1.8,
          "stroke-linejoin": "round",
          "data-part": "facial-hair",
        })
      );
    },
    full_beard(group, head, hairStyle) {
      const outer = headLowerPerimeter(head, 52, 1.8, 28);
      const xInnerR = +(50 + headHalfWidthAtY(head, 52) - 5.2).toFixed(2);
      const xInnerL = +(50 - headHalfWidthAtY(head, 52) + 5.2).toFixed(2);
      const outerCmds = outer.map((p, i) => `${i === 0 ? "M" : "L"}${p.x} ${p.y}`).join(" ");
      group.appendChild(
        svgEl("path", {
          d: `${outerCmds} Q${xInnerL} 64 36.5 73 Q50 76.2 63.5 73 Q${xInnerR} 64 ${outer[0].x} ${outer[0].y} Z`,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "facial-hair",
        })
      );
    },
  };

  const FACE_DETAILS_RENDERERS = {
    none() {},
    freckles(group, faceColor) {
      const dotColor = hexRelativeLuminance(faceColor) < 0.16 ? "#e8c5a5" : "#8a4f2d";
      const pts = [
        [29.5, 57.5],
        [33.5, 59],
        [31.5, 61.5],
        [70.5, 57.5],
        [66.5, 59],
        [68.5, 61.5],
      ];
      for (const [cx, cy] of pts) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy,
            r: 1.5,
            fill: dotColor,
            opacity: "0.85",
            "data-part": "face-detail",
          })
        );
      }
    },
    tears(group) {
      for (const cx of [35.5, 64.5]) {
        group.appendChild(
          svgEl("path", {
            d: `M${cx} 54.5 Q${cx + 3.2} 59.5 ${cx + 3.2} 61.6 A3.2 3.2 0 1 1 ${cx - 3.2} 61.6 Q${cx - 3.2} 59.5 ${cx} 54.5 Z`,
            fill: "#38bdf8",
            stroke: "#0369a1",
            "stroke-width": 1.4,
            "data-part": "face-detail",
          })
        );
        group.appendChild(
          svgEl("circle", {
            cx: cx - 1,
            cy: 61,
            r: 0.9,
            fill: "#ffffff",
          })
        );
      }
    },
    sweat(group) {
      group.appendChild(
        svgEl("path", {
          d: "M67.5 34.5 Q71.3 40.5 71.3 43 A3.8 3.8 0 1 1 63.7 43 Q63.7 40.5 67.5 34.5 Z",
          fill: "#38bdf8",
          stroke: "#0369a1",
          "stroke-width": 1.6,
          "data-part": "face-detail",
        })
      );
      group.appendChild(
        svgEl("circle", { cx: 66.2, cy: 42.3, r: 1.0, fill: "#ffffff" })
      );
    },
    bandage(group) {
      const g = svgEl("g", {
        transform: "translate(33 60) rotate(-18)",
        "data-part": "face-detail",
      });
      g.appendChild(
        svgEl("rect", {
          x: -7,
          y: -3.2,
          width: 14,
          height: 6.4,
          rx: 2,
          fill: "#f8fafc",
          stroke: "#1f2328",
          "stroke-width": 1.7,
        })
      );
      g.appendChild(
        svgEl("rect", {
          x: -2.6,
          y: -2.2,
          width: 5.2,
          height: 4.4,
          rx: 0.8,
          fill: "#e2e8f0",
        })
      );
      group.appendChild(g);
    },
    blush(group) {
      for (const cx of [31.5, 68.5]) {
        group.appendChild(
          svgEl("ellipse", {
            cx,
            cy: 58.5,
            rx: 5.6,
            ry: 3.0,
            fill: "#f27d7d",
            opacity: "0.7",
            "data-part": "face-detail",
          })
        );
      }
    },
    scar_eye(group) {
      group.appendChild(
        svgEl("path", {
          d: "M38.5 34 L40.5 58 M37 40 L41.5 39 M37.5 45 L42 44",
          fill: "none",
          stroke: "#991b1b",
          "stroke-width": 2.2,
          "stroke-linecap": "round",
          "data-part": "face-detail",
        })
      );
    },
    scar_cheek(group) {
      group.appendChild(
        svgEl("path", {
          d: "M61 56 L69.5 62 M68 55 L62.5 63",
          fill: "none",
          stroke: "#991b1b",
          "stroke-width": 2.3,
          "stroke-linecap": "round",
          "data-part": "face-detail",
        })
      );
    },
    paint_tiger(group) {
      for (const [x1, x2] of [
        [27.5, 34.5],
        [72.5, 65.5],
      ]) {
        for (const [y1, y2, col] of [
          [56, 57, "#ea580c"],
          [59.5, 60, "#1f2328"],
          [63, 62.5, "#ea580c"],
        ]) {
          group.appendChild(
            svgEl("path", {
              d: `M${x1} ${y1} L${x2} ${y2}`,
              stroke: col,
              "stroke-width": 2.3,
              "stroke-linecap": "round",
              "data-part": "face-detail",
            })
          );
        }
      }
    },
    paint_star(group) {
      group.appendChild(
        svgEl("path", {
          d: "M61 39.5 L63.6 46.5 L71 47.5 L65.5 52 L67 59.5 L61 55.5 L55 59.5 L56.5 52 L51 47.5 L58.4 46.5 Z",
          fill: "#06b6d4",
          stroke: "#ec4899",
          "stroke-width": 1.7,
          "stroke-linejoin": "round",
          "data-part": "face-detail",
        })
      );
    },
  };

  function drawHeadAndEars(group, head, faceColor, ink) {
    const halfEarW = headHalfWidthAtY(head, 54);
    for (const cx of [+(50 - halfEarW).toFixed(2), +(50 + halfEarW).toFixed(2)]) {
      group.appendChild(
        svgEl("circle", {
          cx,
          cy: 54,
          r: 5.5,
          fill: faceColor,
          stroke: ink,
          "stroke-width": 2.4,
        })
      );
    }
    const drawHead = HEAD_RENDERERS[head] || HEAD_RENDERERS[DEFAULTS.head];
    drawHead(group, faceColor, ink);
  }

  function drawEyebrows(group, eyebrows, ink) {
    const spec = Object.prototype.hasOwnProperty.call(EYEBROW_SPECS, eyebrows)
      ? EYEBROW_SPECS[eyebrows]
      : EYEBROW_SPECS[DEFAULTS.eyebrows];
    if (Array.isArray(spec.dots)) {
      for (const [cx, cy] of spec.dots) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy,
            r: 2.7,
            fill: ink,
            "data-part": "eyebrow",
          })
        );
      }
      return;
    }
    for (const d of spec.paths) {
      group.appendChild(
        svgEl("path", {
          d,
          fill: "none",
          stroke: ink,
          "stroke-width": spec.strokeWidth || 3.2,
          "stroke-linecap": "round",
          "data-part": "eyebrow",
        })
      );
    }
  }

  function renderAvatarSvg(rawAvatar, sizePx = 32, renderOpts = null) {
    const avatar = normalizeAvatar(rawAvatar);
    const ink = resolveOutlineInk(avatar.face_color, avatar.outline_color);
    const headwearRule = HEADWEAR_RULES[avatar.headwear] || HEADWEAR_RULES.none;
    const isFullCoverHat = headwearRule.hairClip === "full_cover";
    const isHijab = headwearRule.hairClip === "hijab_cover";
    clipCounter += 1;
    const clipId = `wr-av-clip-${clipCounter}`;
    const hatClipId = `wr-av-hatclip-${clipCounter}`;
    const hairGradId = `wr-av-hgrad-${clipCounter}`;
    const bgGradId = `wr-av-bggrad-${clipCounter}`;

    const svg = svgEl("svg", {
      viewBox: "0 0 100 100",
      width: sizePx,
      height: sizePx,
      class: "avatar-svg",
      role: "img",
      "aria-hidden": "true",
    });

    const defs = svgEl("defs");
    const clipPath = svgEl("clipPath", { id: clipId });
    clipPath.appendChild(svgEl("circle", { cx: 50, cy: 50, r: 49 }));
    defs.appendChild(clipPath);
    if (isFullCoverHat && typeof headwearRule.clipBackY === "number") {
      const hatClip = svgEl("clipPath", { id: hatClipId });
      hatClip.appendChild(
        svgEl("rect", {
          x: 0,
          y: headwearRule.clipBackY,
          width: 100,
          height: 100 - headwearRule.clipBackY,
        })
      );
      defs.appendChild(hatClip);
    }
    const hairStyle = hairStyleForFace(
      avatar.face_color,
      avatar.hair_color,
      defs,
      hairGradId,
      avatar.outline_color
    );
    svg.appendChild(defs);

    const clipped = svgEl("g", { "clip-path": `url(#${clipId})` });
    renderBackdropLayer(clipped, avatar.bg_color, defs, bgGradId, renderOpts);

    const drawBackHair = HAIR_BACK_RENDERERS[avatar.hair];
    if (!isHijab && drawBackHair && !(isFullCoverHat && CROWN_BACK_HAIRS.has(avatar.hair))) {
      if (isFullCoverHat) {
        const backWrap = svgEl("g", {
          "clip-path": `url(#${hatClipId})`,
          "data-part": "hair-back-clipped",
        });
        drawBackHair(backWrap, hairStyle, avatar.head);
        clipped.appendChild(backWrap);
      } else {
        drawBackHair(clipped, hairStyle, avatar.head);
      }
    }
    drawHeadAndEars(clipped, avatar.head, avatar.face_color, ink);

    const lowerFacialSet = new Set([
      "goatee",
      "full_beard",
      "soul_patch",
      "chinstrap",
      "mutton_chops",
      "anchor",
    ]);
    if (lowerFacialSet.has(avatar.facial_hair)) {
      FACIAL_HAIR_RENDERERS[avatar.facial_hair](clipped, avatar.head, hairStyle);
    }

    (NOSE_RENDERERS[avatar.nose] || NOSE_RENDERERS[DEFAULTS.nose])(
      clipped,
      ink,
      avatar.face_color
    );

    (EYE_RENDERERS[avatar.eyes] || EYE_RENDERERS[DEFAULTS.eyes])(
      clipped,
      ink,
      avatar.eye_color,
      avatar.face_color
    );
    drawEyebrows(clipped, avatar.eyebrows, ink);

    const drawDetail = FACE_DETAILS_RENDERERS[avatar.face_details];
    if (drawDetail) {
      drawDetail(clipped, avatar.face_color);
    }

    (MOUTH_RENDERERS[avatar.mouth] || MOUTH_RENDERERS[DEFAULTS.mouth])(clipped, ink);

    const upperFacialSet = new Set([
      "handlebar",
      "walrus",
      "chevron",
      "pencil",
      "dali",
    ]);
    if (upperFacialSet.has(avatar.facial_hair)) {
      FACIAL_HAIR_RENDERERS[avatar.facial_hair](clipped, avatar.head, hairStyle);
    } else if (avatar.facial_hair === "anchor") {
      FACIAL_HAIR_RENDERERS.chevron(clipped, avatar.head, hairStyle);
    }

    if (!isFullCoverHat && !isHijab) {
      const drawFrontHair = HAIR_FRONT_RENDERERS[avatar.hair];
      if (drawFrontHair) {
        drawFrontHair(clipped, avatar.head, hairStyle);
      }
    }

    const drawEyewear = EYEWEAR_RENDERERS[avatar.eyewear];
    if (drawEyewear) {
      drawEyewear(clipped, avatar.head, ink);
    }

    const drawEarrings = EARRINGS_RENDERERS[avatar.earrings];
    if (drawEarrings) {
      drawEarrings(clipped, avatar.head);
    }

    const drawHeadwear = HEADWEAR_RENDERERS[avatar.headwear];
    if (drawHeadwear) {
      drawHeadwear(clipped, avatar.head, avatar.hair, ink);
    }

    applyOutlineAndLineStyle(clipped, avatar.outline_color, ink, avatar.line_style);

    svg.appendChild(clipped);
    svg.appendChild(
      svgEl("circle", {
        cx: 50,
        cy: 50,
        r: 48.7,
        fill: "none",
        stroke: "rgba(0,0,0,0.14)",
        "stroke-width": 2.4,
      })
    );
    return svg;
  }

  window.WikiRaceAvatar = {
    CATEGORIES,
    DEFAULTS,
    CATALOG,
    HEAD_OPTIONS: CATALOG.head,
    EYE_OPTIONS: CATALOG.eyes,
    EYEBROW_OPTIONS: CATALOG.eyebrows,
    NOSE_OPTIONS: CATALOG.nose,
    MOUTH_OPTIONS: CATALOG.mouth,
    HAIR_OPTIONS: CATALOG.hair,
    HAIR_COLOR_OPTIONS: CATALOG.hair_color,
    EYE_COLOR_OPTIONS: CATALOG.eye_color,
    FACIAL_HAIR_OPTIONS: CATALOG.facial_hair,
    FACE_DETAILS_OPTIONS: CATALOG.face_details,
    EYEWEAR_OPTIONS: CATALOG.eyewear,
    HEADWEAR_OPTIONS: CATALOG.headwear,
    EARRINGS_OPTIONS: CATALOG.earrings,
    LINE_STYLE_OPTIONS: CATALOG.line_style,
    OUTLINE_COLOR_OPTIONS: CATALOG.outline_color,
    FACE_COLOR_OPTIONS: CATALOG.face_color,
    BG_COLOR_OPTIONS: CATALOG.bg_color,
    LAYER_RULES,
    randomAvatar,
    isHighContrastAvatar,
    defaultAvatar,
    normalizeAvatar,
    hexRelativeLuminance,
    lineInkForFace,
    resolveOutlineInk,
    hairStyleForFace,
    headHalfWidthAtY,
    headLowerPerimeter,
    renderAvatarSvg,
  };
})();
