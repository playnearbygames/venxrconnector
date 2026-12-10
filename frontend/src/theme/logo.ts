/** The venxr mark as a standalone SVG document (favicon). The React <Logo> draws the same shape. */
export const logoSvgDocument = (fill: string) =>
  `<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32" viewBox="0 0 32 32"><rect width="32" height="32" rx="9" fill="${fill}"/><path d="M8.5 10.5 16 22l7.5-11.5" fill="none" stroke="#fff" stroke-width="2.8" stroke-linecap="round" stroke-linejoin="round"/><circle cx="23.5" cy="10.5" r="2.6" fill="#ffffff" fill-opacity=".75"/></svg>`;
