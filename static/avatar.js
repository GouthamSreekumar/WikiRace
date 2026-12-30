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

  function pickRandom(items) {
    return items[Math.floor(Math.random() * items.length)].id;
  }

  function randomAvatar() {
    const out = {};
    for (const cat of CATEGORIES) {
      out[cat.key] = pickRandom(cat.options);
    }
    return out;
  }

  function defaultAvatar() {
    return { ...DEFAULTS };
  }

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

  function hairStyleForFace(faceHex, hairColorId = DEFAULTS.hair_color, defsEl = null, gradId = "") {
    const faceLum = hexRelativeLuminance(faceHex);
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
      if (faceLum < 0.16 && minLum < 0.08) {
        return {
          fill: fillRef,
          stroke: "rgba(244, 239, 230, 0.45)",
          strokeWidth: 1.7,
        };
      }
      return {
        fill: fillRef,
        stroke: faceLum < 0.16 ? "#f4efe6" : "#1f2328",
        strokeWidth: 2.3,
      };
    }

    const chosenHair =
      typeof hairColorId === "string" && /^#[0-9a-fA-F]{6}$/.test(hairColorId)
        ? hairColorId
        : DEFAULTS.hair_color;
    const hairLum = hexRelativeLuminance(chosenHair);
    if (faceLum < 0.16 && hairLum < 0.08) {
      return {
        fill: chosenHair === "#2a262c" ? "#161419" : chosenHair,
        stroke: "rgba(244, 239, 230, 0.42)",
        strokeWidth: 1.6,
      };
    }
    return {
      fill: chosenHair,
      stroke: faceLum < 0.16 ? "#f4efe6" : "#1f2328",
      strokeWidth: 2.3,
    };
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
    blush: { hairClip: "none", clipBackY: null },
    round_glasses: { hairClip: "none", clipBackY: null },
    sunglasses: { hairClip: "none", clipBackY: null },
    earrings: { hairClip: "none", clipBackY: null },
    headband: { hairClip: "band_over", clipBackY: null },
    cap: { hairClip: "full_cover", clipBackY: 30.5 },
  };

  const LAYER_RULES = {
    order: LAYER_ORDER,
    headwearRules: HEADWEAR_RULES,
    compatibilityNotes: [
      "full_cover headwear hides front hair and high crown buns while clipping back hair below clipBackY.",
      "band_over headwear renders over front hair using head width plus hair padding.",
      "eyewear renders after front hair and before top headwear.",
      "mouth renders over lower_facial_hair (beard/goatee) and beneath mustache (handlebar/walrus).",
    ],
  };

  function headHalfWidthAtY(head, y) {
    if (head === "oval") {
      const dy = (54 - y) / 30;
      if (Math.abs(dy) >= 1) return 0;
      return 25.5 * Math.sqrt(1 - dy * dy);
    }
    if (head === "square") {
      if (y >= 41) return 27;
      if (y <= 26) return 12;
      const dy = 41 - y;
      return 12 + Math.sqrt(Math.max(0, 225 - dy * dy));
    }
    const dy = 54 - y;
    if (Math.abs(dy) >= 28) return 0;
    return Math.sqrt(28 * 28 - dy * dy);
  }

  function headUpperPerimeter(head, yBottom = 44, steps = 24) {
    const xL = 50 - headHalfWidthAtY(head, yBottom);
    const xR = 50 + headHalfWidthAtY(head, yBottom);
    const pts = [];
    for (let i = 0; i <= steps; i += 1) {
      const t = i / steps;
      const x = xL + t * (xR - xL);
      const dx = Math.abs(x - 50);
      let y;
      if (head === "oval") {
        y = 54 - 30 * Math.sqrt(Math.max(0, 1 - (dx / 25.5) ** 2));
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
      pts.push({ x, y, t });
    }
    return pts;
  }

  function headLowerPerimeter(head, yTop = 52, extraChin = 1.6, steps = 28) {
    const pts = [];
    for (let i = 0; i <= steps; i += 1) {
      const t = i / steps;
      const angle = t * Math.PI; // 0 (right) -> pi/2 (chin) -> pi (left)
      let x;
      let y;
      const env = Math.sin(angle);
      if (head === "oval") {
        x = 50 + (25.5 + extraChin * 0.55 * env) * Math.cos(angle);
        y = 54 + (30 + extraChin * env) * Math.sin(angle);
      } else if (head === "square") {
        // Right side (0..0.22), bottom corners/chin (0.22..0.78), left side (0.78..1)
        const halfW = 27 + extraChin * 0.45 * env;
        x = 50 + halfW * Math.cos(angle);
        const dx = Math.abs(x - 50);
        if (dx <= 12) {
          y = 82 + extraChin * env;
        } else {
          const rx = Math.min(15, dx - 12);
          y = 67 + Math.sqrt(Math.max(0, 225 - rx * rx)) + extraChin * env;
        }
        if (t === 0 || t === 1) y = yTop;
        else y = Math.max(yTop, y);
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
      pts.push({ x: +x.toFixed(2), y: +y.toFixed(2) });
    }
    return pts;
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
  };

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
  };

  const HAIR_BACK_RENDERERS = {
    bob(group, hairStyle) {
      group.appendChild(
        svgEl("path", {
          d: "M21 50 C19 25 32 16 50 16 C68 16 81 25 79 50 L82 72 C76 76 70 76 68 70 L68 50 L32 50 L32 70 C30 76 24 76 18 72 Z",
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
        })
      );
    },
    curly(group, hairStyle) {
      group.appendChild(
        svgEl("path", {
          d: "M22 48 C15 44 16 32 24 29 C23 20 34 14 42 18 C47 11 58 11 62 18 C71 15 80 22 77 31 C85 35 84 46 77 50 L74 60 L26 60 Z",
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
        })
      );
    },
    bun(group, hairStyle) {
      group.appendChild(
        svgEl("circle", {
          cx: 50,
          cy: 15,
          r: 10.5,
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
        })
      );
    },
  };

  const HAIR_FRONT_RENDERERS = {
    none() {},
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
    curly(group, _head, hairStyle) {
      group.appendChild(
        svgEl("path", {
          d: "M23 39 C24 29 30 27 36 28 C41 24 47 24 51 28 C56 24 64 25 67 28.5 C73 27.5 76 32 77 39 C72 26 63 20 50 20 C37 20 28 26 23 39 Z",
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    spiky(group, _head, hairStyle) {
      group.appendChild(
        svgEl("path", {
          d: "M22 41 L24 23 L33 27 L41 13 L49 25 L59 12 L65 27 L76 21 L78 41 C72 31 62 28 50 28 C38 28 28 31 22 41 Z",
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    bob(group, _head, hairStyle) {
      group.appendChild(
        svgEl("path", {
          d: "M23 41 C24 24 35 19 50 19 C65 19 76 24 77 41 C69 30 59 28 50 28 C41 28 31 30 23 41 Z",
          fill: hairStyle.fill,
          stroke: hairStyle.stroke,
          "stroke-width": hairStyle.strokeWidth,
          "stroke-linejoin": "round",
          "data-part": "hair-front",
        })
      );
    },
    bun(group, head, hairStyle) {
      HAIR_FRONT_RENDERERS.bob(group, head, hairStyle);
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
  };

  const ACCESSORY_RENDERERS = {
    none() {},
    blush() {},
    round_glasses(group, _head, _hair, ink) {
      for (const cx of [38.5, 61.5]) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy: 50,
            r: 8.5,
            fill: "rgba(255,255,255,0.16)",
            stroke: ink,
            "stroke-width": 2.5,
          })
        );
      }
      group.appendChild(
        svgEl("path", {
          d: "M47 50 Q50 48 53 50 M24 49 L30 50 M70 50 L76 49",
          fill: "none",
          stroke: ink,
          "stroke-width": 2.3,
          "stroke-linecap": "round",
        })
      );
    },
    sunglasses(group, _head, _hair, ink) {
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
          d: "M47 47.5 L53 47.5 M24 47.5 L29.5 47.5 M70.5 47.5 L76 47.5",
          fill: "none",
          stroke: ink,
          "stroke-width": 2.4,
          "stroke-linecap": "round",
        })
      );
    },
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
    earrings(group) {
      for (const cx of [20.5, 79.5]) {
        group.appendChild(
          svgEl("circle", {
            cx,
            cy: 60.5,
            r: 3.4,
            fill: "#fbbf24",
            stroke: "#1f2328",
            "stroke-width": 1.9,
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
    goatee(group, head, hairStyle) {
      const chinY = head === "oval" ? 84.5 : 82.5;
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
  };

  function drawHeadAndEars(group, head, faceColor, ink) {
    for (const cx of [22, 78]) {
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

  function renderAvatarSvg(rawAvatar, sizePx = 32) {
    const avatar = normalizeAvatar(rawAvatar);
    const ink = lineInkForFace(avatar.face_color);
    const headwearRule = HEADWEAR_RULES[avatar.accessory] || HEADWEAR_RULES.none;
    const isFullCoverHat = headwearRule.hairClip === "full_cover";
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
    const hairStyle = hairStyleForFace(avatar.face_color, avatar.hair_color, defs, hairGradId);
    const bgFill = resolveBackgroundFill(avatar.bg_color, defs, bgGradId);
    svg.appendChild(defs);

    const clipped = svgEl("g", { "clip-path": `url(#${clipId})` });
    if (bgFill !== null) {
      clipped.appendChild(
        svgEl("circle", { cx: 50, cy: 50, r: 50, fill: bgFill, "data-part": "backdrop" })
      );
    }

    const drawBackHair = HAIR_BACK_RENDERERS[avatar.hair];
    if (drawBackHair && !(isFullCoverHat && avatar.hair === "bun")) {
      if (isFullCoverHat) {
        const backWrap = svgEl("g", {
          "clip-path": `url(#${hatClipId})`,
          "data-part": "hair-back-clipped",
        });
        drawBackHair(backWrap, hairStyle);
        clipped.appendChild(backWrap);
      } else {
        drawBackHair(clipped, hairStyle);
      }
    }
    drawHeadAndEars(clipped, avatar.head, avatar.face_color, ink);

    if (avatar.accessory === "blush") {
      for (const cx of [32, 68]) {
        clipped.appendChild(
          svgEl("ellipse", {
            cx,
            cy: 58.5,
            rx: 5.5,
            ry: 3,
            fill: "#f27d7d",
            opacity: "0.7",
          })
        );
      }
    }

    const drawLowerFacialHair =
      avatar.facial_hair === "goatee" || avatar.facial_hair === "full_beard"
        ? FACIAL_HAIR_RENDERERS[avatar.facial_hair]
        : null;
    if (drawLowerFacialHair) {
      drawLowerFacialHair(clipped, avatar.head, hairStyle);
    }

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

    const drawMustache =
      avatar.facial_hair === "handlebar" || avatar.facial_hair === "walrus"
        ? FACIAL_HAIR_RENDERERS[avatar.facial_hair]
        : null;
    if (drawMustache) {
      drawMustache(clipped, avatar.head, hairStyle);
    }

    if (!isFullCoverHat) {
      const drawFrontHair = HAIR_FRONT_RENDERERS[avatar.hair];
      if (drawFrontHair) {
        drawFrontHair(clipped, avatar.head, hairStyle);
      }
    }

    const drawAccessory = ACCESSORY_RENDERERS[avatar.accessory];
    if (drawAccessory) {
      drawAccessory(clipped, avatar.head, avatar.hair, ink);
    }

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
    MOUTH_OPTIONS: CATALOG.mouth,
    HAIR_OPTIONS: CATALOG.hair,
    HAIR_COLOR_OPTIONS: CATALOG.hair_color,
    EYE_COLOR_OPTIONS: CATALOG.eye_color,
    FACIAL_HAIR_OPTIONS: CATALOG.facial_hair,
    FACE_DETAILS_OPTIONS: CATALOG.face_details,
    ACCESSORY_OPTIONS: CATALOG.accessory,
    FACE_COLOR_OPTIONS: CATALOG.face_color,
    BG_COLOR_OPTIONS: CATALOG.bg_color,
    LAYER_RULES,
    randomAvatar,
    defaultAvatar,
    normalizeAvatar,
    hexRelativeLuminance,
    lineInkForFace,
    hairStyleForFace,
    headHalfWidthAtY,
    headLowerPerimeter,
    renderAvatarSvg,
  };
})();
