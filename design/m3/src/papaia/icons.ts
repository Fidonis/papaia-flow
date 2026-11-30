// Icon subset of Lucide 0.460.0 (https://lucide.dev), ISC licence (text in
// THIRD_PARTY_LICENSES.md), taken from the vendored set of the papaia Studio
// console (Fidonis GmbH, Apache-2.0) so that Flow uses the same icons.
// Keys are the names used in the designs; the comment names the Lucide icon.

export type IconNode = readonly (readonly [string, Readonly<Record<string, string>>])[];

export const ICONS = {
  "mail": [["rect", {"width":"20","height":"16","x":"2","y":"4","rx":"2"}], ["path", {"d":"m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"}]], // lucide: mail
  "form": [["path", {"d":"m18 5-2.414-2.414A2 2 0 0 0 14.172 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2"}], ["path", {"d":"M21.378 12.626a1 1 0 0 0-3.004-3.004l-4.01 4.012a2 2 0 0 0-.506.854l-.837 2.87a.5.5 0 0 0 .62.62l2.87-.837a2 2 0 0 0 .854-.506z"}], ["path", {"d":"M8 18h1"}]], // lucide: file-pen-line
  "clock": [["circle", {"cx":"12","cy":"12","r":"10"}], ["polyline", {"points":"12 6 12 12 16 14"}]], // lucide: clock
  "file": [["path", {"d":"M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"}], ["path", {"d":"M14 2v4a2 2 0 0 0 2 2h4"}], ["path", {"d":"M10 9H8"}], ["path", {"d":"M16 13H8"}], ["path", {"d":"M16 17H8"}]], // lucide: file-text
  "spark": [["path", {"d":"M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z"}], ["path", {"d":"M20 3v4"}], ["path", {"d":"M22 5h-4"}], ["path", {"d":"M4 17v2"}], ["path", {"d":"M5 18H3"}]], // lucide: sparkles
  "book": [["path", {"d":"M12 7v14"}], ["path", {"d":"M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z"}]], // lucide: book-open
  "check": [["path", {"d":"M20 6 9 17l-5-5"}]], // lucide: check
  "approve": [["circle", {"cx":"12","cy":"12","r":"10"}], ["path", {"d":"m9 12 2 2 4-4"}]], // lucide: circle-check
  "bell": [["path", {"d":"M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"}], ["path", {"d":"M10.3 21a1.94 1.94 0 0 0 3.4 0"}]], // lucide: bell
  "branch": [["line", {"x1":"6","x2":"6","y1":"3","y2":"15"}], ["circle", {"cx":"18","cy":"6","r":"3"}], ["circle", {"cx":"6","cy":"18","r":"3"}], ["path", {"d":"M18 9a9 9 0 0 1-9 9"}]], // lucide: git-branch
  "parallel": [["rect", {"width":"18","height":"18","x":"3","y":"3","rx":"2"}], ["path", {"d":"M9 3v18"}], ["path", {"d":"M15 3v18"}]], // lucide: columns-3
  "loop": [["path", {"d":"M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"}], ["path", {"d":"M21 3v5h-5"}], ["path", {"d":"M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"}], ["path", {"d":"M8 16H3v5"}]], // lucide: refresh-cw
  "pause": [["rect", {"x":"14","y":"4","width":"4","height":"16","rx":"1"}], ["rect", {"x":"6","y":"4","width":"4","height":"16","rx":"1"}]], // lucide: pause
  "shield": [["path", {"d":"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"}], ["path", {"d":"m9 12 2 2 4-4"}]], // lucide: shield-check
  "send": [["path", {"d":"M14.536 21.686a.5.5 0 0 0 .937-.024l6.5-19a.496.496 0 0 0-.635-.635l-19 6.5a.5.5 0 0 0-.024.937l7.93 3.18a2 2 0 0 1 1.112 1.11z"}], ["path", {"d":"m21.854 2.147-10.94 10.939"}]], // lucide: send
  "folder": [["path", {"d":"M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"}]], // lucide: folder
  "db": [["ellipse", {"cx":"12","cy":"5","rx":"9","ry":"3"}], ["path", {"d":"M3 5V19A9 3 0 0 0 21 19V5"}], ["path", {"d":"M3 12A9 3 0 0 0 21 12"}]], // lucide: database
  "note": [["path", {"d":"M15 12h-5"}], ["path", {"d":"M15 8h-5"}], ["path", {"d":"M19 17V5a2 2 0 0 0-2-2H4"}], ["path", {"d":"M8 21h12a2 2 0 0 0 2-2v-1a1 1 0 0 0-1-1H11a1 1 0 0 0-1 1v1a2 2 0 1 1-4 0V5a2 2 0 1 0-4 0v2a1 1 0 0 0 1 1h3"}]], // lucide: scroll-text
  "stop": [["path", {"d":"M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"}], ["line", {"x1":"4","x2":"4","y1":"22","y2":"15"}]], // lucide: flag
  "user": [["path", {"d":"M19 21v-2a4 4 0 0 0-4-4H9a4 4 0 0 0-4 4v2"}], ["circle", {"cx":"12","cy":"7","r":"4"}]], // lucide: user
  "users": [["path", {"d":"M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"}], ["circle", {"cx":"9","cy":"7","r":"4"}], ["path", {"d":"M22 21v-2a4 4 0 0 0-3-3.87"}], ["path", {"d":"M16 3.13a4 4 0 0 1 0 7.75"}]], // lucide: users
  "task": [["rect", {"width":"8","height":"4","x":"8","y":"2","rx":"1","ry":"1"}], ["path", {"d":"M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"}], ["path", {"d":"m9 14 2 2 4-4"}]], // lucide: clipboard-check
  "play": [["polygon", {"points":"6 3 20 12 6 21 6 3"}]], // lucide: play
  "home": [["path", {"d":"M15 21v-8a1 1 0 0 0-1-1h-4a1 1 0 0 0-1 1v8"}], ["path", {"d":"M3 10a2 2 0 0 1 .709-1.528l7-5.999a2 2 0 0 1 2.582 0l7 5.999A2 2 0 0 1 21 10v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"}]], // lucide: house
  "list": [["path", {"d":"M3 12h.01"}], ["path", {"d":"M3 18h.01"}], ["path", {"d":"M3 6h.01"}], ["path", {"d":"M8 12h13"}], ["path", {"d":"M8 18h13"}], ["path", {"d":"M8 6h13"}]], // lucide: list
  "inbox": [["polyline", {"points":"22 12 16 12 14 15 10 15 8 12 2 12"}], ["path", {"d":"M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"}]], // lucide: inbox
  "search": [["circle", {"cx":"11","cy":"11","r":"8"}], ["path", {"d":"m21 21-4.3-4.3"}]], // lucide: search
  "plus": [["path", {"d":"M5 12h14"}], ["path", {"d":"M12 5v14"}]], // lucide: plus
  "trash": [["path", {"d":"M3 6h18"}], ["path", {"d":"M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"}], ["path", {"d":"M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"}], ["line", {"x1":"10","x2":"10","y1":"11","y2":"17"}], ["line", {"x1":"14","x2":"14","y1":"11","y2":"17"}]], // lucide: trash-2
  "warn": [["path", {"d":"m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"}], ["path", {"d":"M12 9v4"}], ["path", {"d":"M12 17h.01"}]], // lucide: triangle-alert
  "eye": [["path", {"d":"M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"}], ["circle", {"cx":"12","cy":"12","r":"3"}]], // lucide: eye
  "lock": [["rect", {"width":"18","height":"11","x":"3","y":"11","rx":"2","ry":"2"}], ["path", {"d":"M7 11V7a5 5 0 0 1 10 0v4"}]], // lucide: lock
  "code": [["path", {"d":"M10 12.5 8 15l2 2.5"}], ["path", {"d":"m14 12.5 2 2.5-2 2.5"}], ["path", {"d":"M14 2v4a2 2 0 0 0 2 2h4"}], ["path", {"d":"M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7z"}]], // lucide: file-code
  "x": [["path", {"d":"M18 6 6 18"}], ["path", {"d":"m6 6 12 12"}]], // lucide: x
  "settings": [["path", {"d":"M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"}], ["circle", {"cx":"12","cy":"12","r":"3"}]], // lucide: settings
  "sun": [["circle", {"cx":"12","cy":"12","r":"4"}], ["path", {"d":"M12 2v2"}], ["path", {"d":"M12 20v2"}], ["path", {"d":"m4.93 4.93 1.41 1.41"}], ["path", {"d":"m17.66 17.66 1.41 1.41"}], ["path", {"d":"M2 12h2"}], ["path", {"d":"M20 12h2"}], ["path", {"d":"m6.34 17.66-1.41 1.41"}], ["path", {"d":"m19.07 4.93-1.41 1.41"}]], // lucide: sun
  "moon": [["path", {"d":"M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z"}]], // lucide: moon
  "help": [["circle", {"cx":"12","cy":"12","r":"10"}], ["path", {"d":"M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"}], ["path", {"d":"M12 17h.01"}]], // lucide: circle-help
  "sliders": [["line", {"x1":"21","x2":"14","y1":"4","y2":"4"}], ["line", {"x1":"10","x2":"3","y1":"4","y2":"4"}], ["line", {"x1":"21","x2":"12","y1":"12","y2":"12"}], ["line", {"x1":"8","x2":"3","y1":"12","y2":"12"}], ["line", {"x1":"21","x2":"16","y1":"20","y2":"20"}], ["line", {"x1":"12","x2":"3","y1":"20","y2":"20"}], ["line", {"x1":"14","x2":"14","y1":"2","y2":"6"}], ["line", {"x1":"8","x2":"8","y1":"10","y2":"14"}], ["line", {"x1":"16","x2":"16","y1":"18","y2":"22"}]], // lucide: sliders-horizontal
  "filter": [["path", {"d":"M3 6h18"}], ["path", {"d":"M7 12h10"}], ["path", {"d":"M10 18h4"}]], // lucide: list-filter
  "chevronDown": [["path", {"d":"m6 9 6 6 6-6"}]], // lucide: chevron-down
  "chevronRight": [["path", {"d":"m9 18 6-6-6-6"}]], // lucide: chevron-right
  "chevronLeft": [["path", {"d":"m15 18-6-6 6-6"}]], // lucide: chevron-left
  "phone": [["rect", {"width":"14","height":"20","x":"5","y":"2","rx":"2","ry":"2"}], ["path", {"d":"M12 18h.01"}]], // lucide: smartphone
  "arrowDown": [["path", {"d":"M12 5v14"}], ["path", {"d":"m19 12-7 7-7-7"}]], // lucide: arrow-down
  "arrowRight": [["path", {"d":"M5 12h14"}], ["path", {"d":"m12 5 7 7-7 7"}]], // lucide: arrow-right
  "arrange": [["rect", {"width":"7","height":"7","x":"3","y":"3","rx":"1"}], ["rect", {"width":"7","height":"7","x":"14","y":"3","rx":"1"}], ["rect", {"width":"7","height":"7","x":"14","y":"14","rx":"1"}], ["rect", {"width":"7","height":"7","x":"3","y":"14","rx":"1"}]], // lucide: layout-grid
  "templates": [["rect", {"width":"7","height":"7","x":"14","y":"3","rx":"1"}], ["path", {"d":"M10 21V8a1 1 0 0 0-1-1H4a1 1 0 0 0-1 1v12a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-5a1 1 0 0 0-1-1H3"}]], // lucide: blocks
  "history": [["path", {"d":"M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"}], ["path", {"d":"M3 3v5h5"}], ["path", {"d":"M12 7v5l4 2"}]], // lucide: history
  "info": [["circle", {"cx":"12","cy":"12","r":"10"}], ["path", {"d":"M12 16v-4"}], ["path", {"d":"M12 8h.01"}]], // lucide: info
  "lightbulb": [["path", {"d":"M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 1.3 1.5 1.5 2.5"}], ["path", {"d":"M9 18h6"}], ["path", {"d":"M10 22h4"}]], // lucide: lightbulb
  "rocket": [["path", {"d":"M4.5 16.5c-1.5 1.26-2 5-2 5s3.74-.5 5-2c.71-.84.7-2.13-.09-2.91a2.18 2.18 0 0 0-2.91-.09z"}], ["path", {"d":"m12 15-3-3a22 22 0 0 1 2-3.95A12.88 12.88 0 0 1 22 2c0 2.72-.78 7.5-6 11a22.35 22.35 0 0 1-4 2z"}], ["path", {"d":"M9 12H4s.55-3.03 2-4c1.62-1.08 5 0 5 0"}], ["path", {"d":"M12 15v5s3.03-.55 4-2c1.08-1.62 0-5 0-5"}]], // lucide: rocket
  "workflow": [["rect", {"width":"8","height":"8","x":"3","y":"3","rx":"2"}], ["path", {"d":"M7 11v4a2 2 0 0 0 2 2h4"}], ["rect", {"width":"8","height":"8","x":"13","y":"13","rx":"2"}]], // lucide: workflow
  "monitor": [["rect", {"width":"20","height":"14","x":"2","y":"3","rx":"2"}], ["line", {"x1":"8","x2":"16","y1":"21","y2":"21"}], ["line", {"x1":"12","x2":"12","y1":"17","y2":"21"}]], // lucide: monitor
  "panelLeft": [["rect", {"width":"18","height":"18","x":"3","y":"3","rx":"2"}], ["path", {"d":"M9 3v18"}]], // lucide: panel-left
  "route": [["circle", {"cx":"6","cy":"19","r":"3"}], ["path", {"d":"M9 19h8.5a3.5 3.5 0 0 0 0-7h-11a3.5 3.5 0 0 1 0-7H15"}], ["circle", {"cx":"18","cy":"5","r":"3"}]], // lucide: route
  "copy": [["rect", {"width":"14","height":"14","x":"8","y":"8","rx":"2","ry":"2"}], ["path", {"d":"M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"}]], // lucide: copy
  "flagIcon": [["path", {"d":"M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"}], ["line", {"x1":"4","x2":"4","y1":"22","y2":"15"}]], // lucide: flag
  "ban": [["circle", {"cx":"12","cy":"12","r":"10"}], ["path", {"d":"m4.9 4.9 14.2 14.2"}]], // lucide: ban
  "circleCheck": [["circle", {"cx":"12","cy":"12","r":"10"}], ["path", {"d":"m9 12 2 2 4-4"}]], // lucide: circle-check
  "circleX": [["circle", {"cx":"12","cy":"12","r":"10"}], ["path", {"d":"m15 9-6 6"}], ["path", {"d":"m9 9 6 6"}]], // lucide: circle-x
  "calendar": [["path", {"d":"M8 2v4"}], ["path", {"d":"M16 2v4"}], ["rect", {"width":"18","height":"18","x":"3","y":"4","rx":"2"}], ["path", {"d":"M3 10h18"}]], // lucide: calendar
  "key": [["path", {"d":"M2.586 17.414A2 2 0 0 0 2 18.828V21a1 1 0 0 0 1 1h3a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h1a1 1 0 0 0 1-1v-1a1 1 0 0 1 1-1h.172a2 2 0 0 0 1.414-.586l.814-.814a6.5 6.5 0 1 0-4-4z"}], ["circle", {"cx":"16.5","cy":"7.5","r":".5","fill":"currentColor"}]], // lucide: key-round
  "network": [["rect", {"x":"16","y":"16","width":"6","height":"6","rx":"1"}], ["rect", {"x":"2","y":"16","width":"6","height":"6","rx":"1"}], ["rect", {"x":"9","y":"2","width":"6","height":"6","rx":"1"}], ["path", {"d":"M5 16v-3a1 1 0 0 1 1-1h12a1 1 0 0 1 1 1v3"}], ["path", {"d":"M12 12V8"}]], // lucide: network
  "undo": [["path", {"d":"M9 14 4 9l5-5"}], ["path", {"d":"M4 9h10.5a5.5 5.5 0 0 1 5.5 5.5a5.5 5.5 0 0 1-5.5 5.5H11"}]], // lucide: undo-2
  "redo": [["path", {"d":"m15 14 5-5-5-5"}], ["path", {"d":"M20 9H9.5A5.5 5.5 0 0 0 4 14.5a5.5 5.5 0 0 0 5.5 5.5H13"}]], // lucide: redo-2
  "upload": [["path", {"d":"M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"}], ["polyline", {"points":"17 8 12 3 7 8"}], ["line", {"x1":"12","x2":"12","y1":"3","y2":"15"}]], // lucide: upload
  "link": [["path", {"d":"M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"}], ["path", {"d":"M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"}]], // lucide: link
  "externalLink": [["path", {"d":"M15 3h6v6"}], ["path", {"d":"M10 14 21 3"}], ["path", {"d":"M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"}]], // lucide: external-link
  "grid": [["rect", {"width":"7","height":"7","x":"3","y":"3","rx":"1"}], ["rect", {"width":"7","height":"7","x":"14","y":"3","rx":"1"}], ["rect", {"width":"7","height":"7","x":"14","y":"14","rx":"1"}], ["rect", {"width":"7","height":"7","x":"3","y":"14","rx":"1"}]], // lucide: layout-grid
  "appWindow": [["rect", {"x":"2","y":"4","width":"20","height":"16","rx":"2"}], ["path", {"d":"M10 4v4"}], ["path", {"d":"M2 8h20"}], ["path", {"d":"M6 4v4"}]], // lucide: app-window
  "globe": [["circle", {"cx":"12","cy":"12","r":"10"}], ["path", {"d":"M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20"}], ["path", {"d":"M2 12h20"}]], // lucide: globe
  "layers": [["path", {"d":"m12.83 2.18a2 2 0 0 0-1.66 0L2.6 6.08a1 1 0 0 0 0 1.83l8.58 3.91a2 2 0 0 0 1.66 0l8.58-3.9a1 1 0 0 0 0-1.83Z"}], ["path", {"d":"m22 17.65-9.17 4.16a2 2 0 0 1-1.66 0L2 17.65"}], ["path", {"d":"m22 12.65-9.17 4.16a2 2 0 0 1-1.66 0L2 12.65"}]], // lucide: layers
  "pencil": [["path", {"d":"M21.174 6.812a1 1 0 0 0-3.986-3.987L3.842 16.174a2 2 0 0 0-.5.83l-1.321 4.352a.5.5 0 0 0 .623.622l4.353-1.32a2 2 0 0 0 .83-.497z"}], ["path", {"d":"m15 5 4 4"}]], // lucide: pencil
  "download": [["path", {"d":"M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"}], ["polyline", {"points":"7 10 12 15 17 10"}], ["line", {"x1":"12","x2":"12","y1":"15","y2":"3"}]], // lucide: download
  "plug": [["path", {"d":"M12 22v-5"}], ["path", {"d":"M9 8V2"}], ["path", {"d":"M15 8V2"}], ["path", {"d":"M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z"}]], // lucide: plug
  "scroll": [["path", {"d":"M15 12h-5"}], ["path", {"d":"M15 8h-5"}], ["path", {"d":"M19 17V5a2 2 0 0 0-2-2H4"}], ["path", {"d":"M8 21h12a2 2 0 0 0 2-2v-1a1 1 0 0 0-1-1H11a1 1 0 0 0-1 1v1a2 2 0 1 1-4 0V5a2 2 0 1 0-4 0v2a1 1 0 0 0 1 1h3"}]], // lucide: scroll-text
  "refresh": [["path", {"d":"M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"}], ["path", {"d":"M21 3v5h-5"}], ["path", {"d":"M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"}], ["path", {"d":"M8 16H3v5"}]], // lucide: refresh-cw
  "userCog": [["circle", {"cx":"18","cy":"15","r":"3"}], ["circle", {"cx":"9","cy":"7","r":"4"}], ["path", {"d":"M10 15H6a4 4 0 0 0-4 4v2"}], ["path", {"d":"m21.7 16.4-.9-.3"}], ["path", {"d":"m15.2 13.9-.9-.3"}], ["path", {"d":"m16.6 18.7.3-.9"}], ["path", {"d":"m19.1 12.2.3-.9"}], ["path", {"d":"m19.6 18.7-.4-1"}], ["path", {"d":"m16.8 12.3-.4-1"}], ["path", {"d":"m14.3 16.6 1-.4"}], ["path", {"d":"m20.7 13.8 1-.4"}]], // lucide: user-cog
  "listFilter": [["path", {"d":"M3 6h18"}], ["path", {"d":"M7 12h10"}], ["path", {"d":"M10 18h4"}]], // lucide: list-filter
  "ellipsis": [["circle", {"cx":"12","cy":"12","r":"1"}], ["circle", {"cx":"19","cy":"12","r":"1"}], ["circle", {"cx":"5","cy":"12","r":"1"}]], // lucide: ellipsis
  "shieldCheck": [["path", {"d":"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"}], ["path", {"d":"m9 12 2 2 4-4"}]], // lucide: shield-check
  "blocks": [["rect", {"width":"7","height":"7","x":"14","y":"3","rx":"1"}], ["path", {"d":"M10 21V8a1 1 0 0 0-1-1H4a1 1 0 0 0-1 1v12a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-5a1 1 0 0 0-1-1H3"}]], // lucide: blocks
  "activity": [["path", {"d":"M22 12h-2.48a2 2 0 0 0-1.93 1.46l-2.35 8.36a.25.25 0 0 1-.48 0L9.24 2.18a.25.25 0 0 0-.48 0l-2.35 8.36A2 2 0 0 1 4.49 12H2"}]], // lucide: activity
  // Added for round 3 from Lucide 0.460.0 (ISC), not in the Studio subset:
  "star": [["path", {"d":"M11.525 2.295a.53.53 0 0 1 .95 0l2.31 4.679a2.123 2.123 0 0 0 1.595 1.16l5.166.756a.53.53 0 0 1 .294.904l-3.736 3.638a2.123 2.123 0 0 0-.611 1.878l.882 5.14a.53.53 0 0 1-.771.56l-4.618-2.428a2.122 2.122 0 0 0-1.973 0L6.396 21.01a.53.53 0 0 1-.77-.56l.881-5.139a2.122 2.122 0 0 0-.611-1.879L2.16 9.795a.53.53 0 0 1 .294-.906l5.165-.755a2.122 2.122 0 0 0 1.597-1.16z"}]], // lucide: star
  "grip": [["circle", {"cx":"9","cy":"12","r":"1"}], ["circle", {"cx":"9","cy":"5","r":"1"}], ["circle", {"cx":"9","cy":"19","r":"1"}], ["circle", {"cx":"15","cy":"12","r":"1"}], ["circle", {"cx":"15","cy":"5","r":"1"}], ["circle", {"cx":"15","cy":"19","r":"1"}]], // lucide: grip-vertical
  "sticky": [["path", {"d":"M16 3H5a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V8Z"}], ["path", {"d":"M15 3v4a2 2 0 0 0 2 2h4"}]], // lucide: sticky-note
  "archive": [["rect", {"width":"20","height":"5","x":"2","y":"3","rx":"1"}], ["path", {"d":"M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8"}], ["path", {"d":"M10 12h4"}]], // lucide: archive
  "share": [["circle", {"cx":"18","cy":"5","r":"3"}], ["circle", {"cx":"6","cy":"12","r":"3"}], ["circle", {"cx":"18","cy":"19","r":"3"}], ["line", {"x1":"8.59","x2":"15.42","y1":"13.51","y2":"17.49"}], ["line", {"x1":"15.41","x2":"8.59","y1":"6.51","y2":"10.49"}]], // lucide: share-2
  "qr": [["rect", {"width":"5","height":"5","x":"3","y":"3","rx":"1"}], ["rect", {"width":"5","height":"5","x":"16","y":"3","rx":"1"}], ["rect", {"width":"5","height":"5","x":"3","y":"16","rx":"1"}], ["path", {"d":"M21 16h-3a2 2 0 0 0-2 2v3"}], ["path", {"d":"M21 21v.01"}], ["path", {"d":"M12 7v3a2 2 0 0 1-2 2H7"}], ["path", {"d":"M3 12h.01"}], ["path", {"d":"M12 3h.01"}], ["path", {"d":"M12 16v.01"}], ["path", {"d":"M16 12h1"}], ["path", {"d":"M21 12v.01"}], ["path", {"d":"M12 21v-1"}]], // lucide: qr-code
  "frame": [["path", {"d":"M5 3a2 2 0 0 0-2 2"}], ["path", {"d":"M19 3a2 2 0 0 1 2 2"}], ["path", {"d":"M21 19a2 2 0 0 1-2 2"}], ["path", {"d":"M5 21a2 2 0 0 1-2-2"}], ["path", {"d":"M9 3h1"}], ["path", {"d":"M9 21h1"}], ["path", {"d":"M14 3h1"}], ["path", {"d":"M14 21h1"}], ["path", {"d":"M3 9v1"}], ["path", {"d":"M21 9v1"}], ["path", {"d":"M3 14v1"}], ["path", {"d":"M21 14v1"}]], // lucide: square-dashed
} satisfies Record<string, IconNode>;

export type IconName = keyof typeof ICONS;
