import 'dotenv/config';
import { existsSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

/** First non-empty value among these env vars (trimmed: stray tabs/spaces in .env are common). */
function envFirst(...names: string[]): string {
  for (const n of names) {
    const v = process.env[n]?.trim();
    if (v) return v;
  }
  return '';
}

function required(name: string): string {
  const v = process.env[name];
  if (!v) throw new Error(`Missing required env var ${name} (see .env.example)`);
  return v;
}

function encryptionKey(): Buffer {
  const key = Buffer.from(required('ENCRYPTION_KEY'), 'base64');
  if (key.length !== 32) throw new Error('ENCRYPTION_KEY must be 32 bytes, base64-encoded');
  return key;
}

const databaseUrl = required('DATABASE_URL');
const sslSetting = (process.env.DATABASE_SSL ?? (databaseUrl.includes('supabase') ? 'require' : 'disable')).toLowerCase();

export const config = {
  port: Number(process.env.PORT ?? 3000),
  baseUrl: (process.env.BASE_URL ?? 'http://localhost:3000').replace(/\/+$/, ''),
  /** Public address shown on the marketing site, docs and demo (the production domain). */
  publicUrl: (process.env.PUBLIC_URL || 'https://mcp.venxr.ai').replace(/\/+$/, ''),
  isProd: process.env.NODE_ENV === 'production',
  databaseUrl,
  databaseSsl: sslSetting === 'require',
  encryptionKey: encryptionKey(),
  /** Google Ads is built but switched off until we're ready to launch it. */
  enableGoogle: process.env.ENABLE_GOOGLE === 'true',
  /** Display & Video 360 connector. Uses the Google OAuth client, so it needs ENABLE_GOOGLE; set ENABLE_DV360=false to hide it. */
  enableDv360: process.env.ENABLE_GOOGLE === 'true' && process.env.ENABLE_DV360 !== 'false',
  adminEmails: (process.env.ADMIN_EMAILS ?? '')
    .split(',')
    .map((e) => e.trim().toLowerCase())
    .filter(Boolean),
  meta: {
    appId: process.env.META_APP_ID ?? '',
    appSecret: process.env.META_APP_SECRET ?? '',
    apiVersion: process.env.META_API_VERSION ?? 'v26.0',
    // Same permissions venxr_v3 asks for. Ignored when META_CONFIG_ID is set.
    scopes:
      process.env.META_SCOPES ||
      'public_profile,ads_read,business_management,pages_show_list,pages_read_engagement,read_insights',
    /** Facebook Login for Business configuration ID. When set, it's used instead of `scopes`. */
    configId: process.env.META_CONFIG_ID ?? '',
    /**
     * Host of the OAuth dialog. business.facebook.com shows "Log in to Business Tools from Meta", which
     * offers both personal Facebook and Managed Meta Account sign-in. www.facebook.com (venxr_v3's choice)
     * only offers personal Facebook login.
     */
    loginHost: process.env.META_LOGIN_HOST || 'business.facebook.com',
  },
  /**
   * The Meta tools (meta_tools/, Python, ~86 tools, copied from venxr_backend-meta_mcp_service).
   * The connector starts them itself as a private helper process on 127.0.0.1 and forwards Meta tool
   * calls to it with the user's stored Meta token. Nothing to configure.
   */
  metaTools: {
    // ../meta_tools from both src/ (tsx) and dist/ (built), whatever the working directory is.
    dir: fileURLToPath(new URL('../meta_tools', import.meta.url)),
    port: 8811,
    get url() {
      return `http://127.0.0.1:${this.port}/mcp`;
    },
    timeoutMs: 120_000,
  },
  /** Google Ads tools (google_tools/, Python, ported from venxr_backend-google_ads_mcp_service). */
  googleTools: {
    dir: fileURLToPath(new URL('../google_tools', import.meta.url)),
    port: 8812,
    get url() {
      return `http://127.0.0.1:${this.port}/mcp`;
    },
    timeoutMs: 120_000,
  },
  /** Paddle Billing (Merchant of Record). PADDLE_ENV=sandbox until the account is approved. */
  paddle: {
    env: (process.env.PADDLE_ENV === 'production' ? 'production' : 'sandbox') as 'production' | 'sandbox',
    apiKey: process.env.PADDLE_API_KEY ?? '',
    clientToken: process.env.PADDLE_CLIENT_TOKEN ?? '',
    webhookSecret: process.env.PADDLE_WEBHOOK_SECRET ?? '',
    get apiBase() {
      return this.env === 'production' ? 'https://api.paddle.com' : 'https://sandbox-api.paddle.com';
    },
  },
  /**
   * RevenueCat: manages subscriptions and entitlements; the payment itself runs on the processor connected
   * in the RevenueCat dashboard (Paddle, or Stripe via RevenueCat Billing).
   */
  revenuecat: {
    /** Production token of the Web Purchase Link (Funnels → Purchase Links → Share URL: https://pay.rev.cat/<token>/…). */
    purchaseLinkToken: process.env.REVENUECAT_PURCHASE_LINK_TOKEN ?? '',
    /** Secret API key (v1) for reading a customer's entitlements and management URL. Server-side only. */
    secretKey: process.env.REVENUECAT_SECRET_API_KEY ?? '',
    /** The exact Authorization header value set on the RevenueCat webhook. */
    webhookAuth: process.env.REVENUECAT_WEBHOOK_AUTH ?? '',
    /** Optional: HMAC signing secret for X-RevenueCat-Webhook-Signature. */
    webhookSigningSecret: process.env.REVENUECAT_WEBHOOK_SIGNING_SECRET ?? '',
    /** Accept SANDBOX purchases (test mode). Defaults to on outside production. */
    allowSandbox: process.env.REVENUECAT_ALLOW_SANDBOX ? process.env.REVENUECAT_ALLOW_SANDBOX === 'true' : process.env.NODE_ENV !== 'production',
  },
  /**
   * Dodo Payments (Merchant of Record, works for Indian individuals). Product IDs per plan come from
   * DODO_PRODUCT_<PLAN>_<MONTH|YEAR> (see plans.ts).
   */
  dodo: {
    env: (process.env.DODO_ENV === 'live_mode' ? 'live_mode' : 'test_mode') as 'live_mode' | 'test_mode',
    apiKey: process.env.DODO_API_KEY ?? '',
    webhookSecret: process.env.DODO_WEBHOOK_SECRET ?? '',
    /**
     * One-time mode: a single one-time product with "Pay What You Want" on (minimum price = cheapest plan).
     * Each checkout charges the plan's price once for 1 month / 1 year; nothing renews. When empty, the
     * DODO_PRODUCT_<PLAN>_<INTERVAL> subscription products are used instead.
     */
    oneTimeProductId: process.env.DODO_ONE_TIME_PRODUCT_ID ?? '',
    get apiBase() {
      return this.env === 'live_mode' ? 'https://live.dodopayments.com' : 'https://test.dodopayments.com';
    },
  },
  /** Which billing integration the site uses: dodo, revenuecat or paddle (direct). */
  billingProvider: (process.env.BILLING_PROVIDER === 'dodo'
    ? 'dodo'
    : process.env.BILLING_PROVIDER === 'paddle'
      ? 'paddle'
      : process.env.BILLING_PROVIDER === 'revenuecat' || process.env.REVENUECAT_PURCHASE_LINK_TOKEN
        ? 'revenuecat'
        : 'paddle') as 'dodo' | 'revenuecat' | 'paddle',
  /** Transactional email (password reset, verification) through Resend. Without a key, emails go to the log. */
  email: {
    resendApiKey: process.env.RESEND_API_KEY ?? '',
    from: process.env.EMAIL_FROM ?? '',
  },
  /**
   * "Continue with …" sign-in. A provider appears on the login page only when its client ID and secret are set.
   * Redirect URI to register with each provider: {BASE_URL}/auth/<provider>/callback.
   * Google and Meta reuse the ads apps' credentials unless separate login apps are configured.
   */
  authProviders: {
    google: {
      clientId: process.env.GOOGLE_LOGIN_CLIENT_ID || process.env.GOOGLE_CLIENT_ID || '',
      clientSecret: process.env.GOOGLE_LOGIN_CLIENT_SECRET || process.env.GOOGLE_CLIENT_SECRET || '',
    },
    github: { clientId: process.env.GITHUB_CLIENT_ID ?? '', clientSecret: process.env.GITHUB_CLIENT_SECRET ?? '' },
    microsoft: {
      clientId: process.env.MICROSOFT_CLIENT_ID ?? '',
      clientSecret: process.env.MICROSOFT_CLIENT_SECRET ?? '',
      tenant: process.env.MICROSOFT_TENANT || 'common',
    },
    facebook: {
      clientId: process.env.FACEBOOK_LOGIN_APP_ID || process.env.META_APP_ID || '',
      clientSecret: process.env.FACEBOOK_LOGIN_APP_SECRET || process.env.META_APP_SECRET || '',
    },
    linkedin: { clientId: process.env.LINKEDIN_CLIENT_ID ?? '', clientSecret: process.env.LINKEDIN_CLIENT_SECRET ?? '' },
  },
  /** Public company details shown on the website and legal pages. */
  company: {
    name: process.env.COMPANY_NAME || 'venxr',
    legalName: process.env.COMPANY_LEGAL_NAME || 'venxr',
    supportEmail: process.env.SUPPORT_EMAIL || 'support@venxr.com',
    address: process.env.COMPANY_ADDRESS || '',
    phone: process.env.COMPANY_PHONE || '',
    /** Payment processor named in the legal pages and FAQ (e.g. "Paddle", "Dodo Payments"). */
    paymentProcessor:
      process.env.PAYMENT_PROCESSOR ||
      (process.env.BILLING_PROVIDER === 'dodo' ? 'Dodo Payments' : process.env.BILLING_PROVIDER === 'revenuecat' ? 'RevenueCat' : 'Paddle'),
  },
  /** Google Ads OAuth client. GOOGLE_ADS_APP_ID / GOOGLE_ADS_APP_SECRET win; GOOGLE_CLIENT_ID / _SECRET are the older names. */
  google: {
    clientId: envFirst('GOOGLE_ADS_APP_ID', 'GOOGLE_CLIENT_ID'),
    clientSecret: envFirst('GOOGLE_ADS_APP_SECRET', 'GOOGLE_CLIENT_SECRET'),
    developerToken: process.env.GOOGLE_ADS_DEVELOPER_TOKEN ?? '',
    adsApiVersion: process.env.GOOGLE_ADS_API_VERSION ?? 'v26',
  },
  /** DV360 OAuth client: DV360_APP_ID / DV360_APP_SECRET, or the Google Ads client when they're not set. */
  dv360: {
    clientId: envFirst('DV360_APP_ID', 'GOOGLE_ADS_APP_ID', 'GOOGLE_CLIENT_ID'),
    clientSecret: envFirst('DV360_APP_SECRET', 'GOOGLE_ADS_APP_SECRET', 'GOOGLE_CLIENT_SECRET'),
  },
};

export const metaConfigured = () => Boolean(config.meta.appId && config.meta.appSecret);
/** The full Meta toolkit is on whenever the meta_tools/ folder is present. */
export const metaToolkitEnabled = () => existsSync(path.join(config.metaTools.dir, 'server.py'));
export const googleToolkitEnabled = () => existsSync(path.join(config.googleTools.dir, 'server.py'));
export const googleConfigured = () =>
  Boolean(config.google.clientId && config.google.clientSecret);
