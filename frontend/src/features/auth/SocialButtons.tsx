import type { AuthProvider } from '../../api/types.ts';
import { BrandIcon } from '../../components/BrandIcon.tsx';
import { ButtonAnchor } from '../../components/Button.tsx';
import { BRAND_ICONS, type Brand } from '../../theme/brandIcons.ts';

export const providerLogo = (id: string): Brand | null => (id in BRAND_ICONS ? (id as Brand) : null);

/** URL that starts social sign-in (a backend redirect, not an SPA route). */
export const socialStartUrl = (provider: string, next: string, mode?: 'link') =>
  `/auth/${encodeURIComponent(provider)}/start?${new URLSearchParams({ ...(mode ? { mode } : {}), next })}`;

/** "Continue with Google" etc., followed by an "or" divider. Nothing when no provider is configured. */
export function SocialButtons({ providers, next, verb }: { providers: AuthProvider[]; next: string; verb: string }) {
  if (!providers.length) return null;
  return (
    <>
      <div className="social">
        {providers.map((p) => {
          const logo = providerLogo(p.id);
          return (
            <ButtonAnchor key={p.id} variant="ghost" block className="social-btn" href={socialStartUrl(p.id, next)}>
              {logo && <BrandIcon name={logo} size={18} />}
              <span>
                {verb} with {p.label}
              </span>
            </ButtonAnchor>
          );
        })}
      </div>
      <div className="or">
        <span>or</span>
      </div>
    </>
  );
}
