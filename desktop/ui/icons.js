// Lines on a grid of 24, drawn in the colour of the text around them.
"use strict";

const ICONS = {
  // The ones that desk.yaml may name for a department.
  bank: "M3.5 9.5 L12 4 L20.5 9.5 Z M6 12.5 V17 M10 12.5 V17 M14 12.5 V17 M18 12.5 V17 M4 20 H20",
  box: "M12 3 L20 7.5 V16.5 L12 21 L4 16.5 V7.5 Z M4 7.5 L12 12 L20 7.5 M12 12 V21",
  cart: "M3 4 H6 L8 15 H18 L20 7 H6.6 M9 19 H9.01 M17 19 H17.01",
  chart: "M4 20 H20 M7.5 20 V12 M12 20 V5 M16.5 20 V9",
  file: "M6 3 H14 L19 8 V21 H6 Z M14 3 V8 H19 M9.5 13 H15.5 M9.5 17 H13.5",
  invoice: "M6 3 H18 V21 L15 19 L12 21 L9 19 L6 21 Z M9 8 H15 M9 12 H15",
  people: "M9 4.5 a3.5 3.5 0 1 0 0 7 a3.5 3.5 0 1 0 0 -7 Z M2.5 20 c0 -3.6 2.9 -5.5 6.5 -5.5 s6.5 1.9 6.5 5.5 M16 5 a3.2 3.2 0 0 1 0 6.2 M18 14.8 c2.2 .7 3.5 2.4 3.5 5.2",
  sales: "M4 17 L10 11 L13.5 14.5 L20 7 M15 7 H20 V12",
  tools: "M4.5 5 H14 C16.5 5 18.5 6.5 19.5 9 H14.5 H4.5 Z M8.5 9 V20 H12 V9",
  truck: "M5 17 H3 V6 H14 V17 H9 M14 10 H18 L21 13.5 V17 H19.5 M15.5 17 H14 M7 15 a2 2 0 1 0 0 4 a2 2 0 1 0 0 -4 Z M17.5 15 a2 2 0 1 0 0 4 a2 2 0 1 0 0 -4 Z",
  // The rest of the app.
  back: "M20 12 H4.5 M11 5.5 L4.5 12 L11 18.5",
  chat: "M4 5 H20 V16 H11 L6.5 20 V16 H4 Z M8.5 10.5 H15.5",
  check: "M5 12.5 L10 17.5 L19 7",
  copy: "M8 8 H20 V20 H8 Z M16 8 V4 H4 V16 H8",
  down: "M12 5 V19 M6 13 L12 19 L18 13",
  download: "M12 4 V15 M7.5 10.5 L12 15 L16.5 10.5 M4.5 19.5 H19.5",
  grid: "M4 4 H10 V10 H4 Z M14 4 H20 V10 H14 Z M4 14 H10 V20 H4 Z M14 14 H20 V20 H14 Z",
  home: "M4 11 L12 4 L20 11 M6 9.5 V20 H18 V9.5 M10 20 V14 H14 V20",
  info: "M12 3.5 a8.5 8.5 0 1 0 0 17 a8.5 8.5 0 1 0 0 -17 Z M12 11 V16 M12 8 H12.01",
  moon: "M20 14.5 A8.5 8.5 0 1 1 9.5 4 A7 7 0 0 0 20 14.5 Z",
  news: "M4 5 H20 V19 H4 Z M7.5 9 H16.5 M7.5 12.5 H12 M7.5 15.5 H12 M15 12.5 H16.5 V15.5 H15 Z",
  pin: "M9 4 H15 L14.5 10 L17.5 13.5 H6.5 L9.5 10 Z M12 13.5 V20",
  right: "M9 5.5 L15.5 12 L9 18.5",
  search: "M11 4 a7 7 0 1 0 0 14 a7 7 0 1 0 0 -14 Z M16 16 L20.5 20.5",
  settings: "M4 7 H13 M17 7 H20 M15 5 V9 M4 17 H7 M11 17 H20 M9 15 V19",
  sun: "M12 8 a4 4 0 1 0 0 8 a4 4 0 1 0 0 -8 Z M12 2.5 V4.5 M12 19.5 V21.5 M2.5 12 H4.5 M19.5 12 H21.5 M5.3 5.3 L6.7 6.7 M17.3 17.3 L18.7 18.7 M5.3 18.7 L6.7 17.3 M17.3 6.7 L18.7 5.3",
  up: "M12 19 V5 M6 11 L12 5 L18 11",
  warn: "M12 4 L21 19.5 H3 Z M12 10 V14 M12 16.8 H12.01",
};

/** A name from a newer server that this app does not know gives the grid. */
function icon(name, size = 16) {
  const made = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
  line.setAttribute("d", Object.hasOwn(ICONS, name) ? ICONS[name] : ICONS.grid);
  for (const [key, value] of Object.entries({
    class: "icon", viewBox: "0 0 24 24", width: size, height: size, "aria-hidden": "true" })) {
    made.setAttribute(key, value);
  }
  made.append(line);
  return made;
}
