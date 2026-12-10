import { BRAND_ICONS, type Brand } from '../theme/brandIcons.ts';
import { BRAND_HEX } from '../theme/index.ts';

/** Inline brand logo. Mono marks (OpenAI, Cursor, GitHub) use currentColor so they follow the theme. */
export function BrandIcon({ name, size = 18 }: { name: Brand; size?: number }) {
  const icon = BRAND_ICONS[name];
  return (
    <svg
      className="brand-ico"
      width={size}
      height={size}
      viewBox={icon.viewBox}
      fill={'fill' in icon ? icon.fill : undefined}
      fillRule={'fillRule' in icon ? icon.fillRule : undefined}
      aria-hidden="true"
      focusable="false"
      xmlns="http://www.w3.org/2000/svg"
      // Trusted, static SVG markup bundled with the app (src/theme/brandIcons.ts), never user input.
      dangerouslySetInnerHTML={{ __html: icon.body }}
    />
  );
}

/** The venxr mark in the palette's brand colour. */
export function Logo({ size = 28 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true">
      <rect width="32" height="32" rx="9" fill={BRAND_HEX} />
      <path
        d="M8.5 10.5 16 22l7.5-11.5"
        fill="none"
        stroke="#fff"
        strokeWidth="2.8"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <circle cx="23.5" cy="10.5" r="2.6" fill="#ffffff" fillOpacity=".75" />
    </svg>
  );
}
