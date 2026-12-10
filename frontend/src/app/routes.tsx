import type { ComponentType } from 'react';
import type { RouteObject } from 'react-router';
import { NotFoundPage } from './NotFoundPage.tsx';
import { SiteLayout } from './layouts/SiteLayout.tsx';

/**
 * Every page of the app. Pages load on demand (one chunk each); layouts decide who may see them:
 * SiteLayout (public), AuthLayout (sign-in screens), AppLayout (/dashboard, signed in), AdminLayout (/admin).
 */
const page = (load: () => Promise<{ default: ComponentType }>) => async () => ({ Component: (await load()).default });

export const routes: RouteObject[] = [
  {
    Component: SiteLayout,
    children: [
      { index: true, lazy: page(() => import('../features/marketing/HomePage.tsx')) },
      { path: 'pricing', lazy: page(() => import('../features/marketing/PricingPage.tsx')) },
      { path: 'docs', lazy: page(() => import('../features/marketing/DocsPage.tsx')) },
      { path: 'security', lazy: page(() => import('../features/marketing/legal/SecurityPage.tsx')) },
      { path: 'privacy', lazy: page(() => import('../features/marketing/legal/PrivacyPage.tsx')) },
      { path: 'terms', lazy: page(() => import('../features/marketing/legal/TermsPage.tsx')) },
      { path: 'refunds', lazy: page(() => import('../features/marketing/legal/RefundsPage.tsx')) },
      { path: 'contact', lazy: page(() => import('../features/marketing/legal/ContactPage.tsx')) },
      { path: 'data-deletion', lazy: page(() => import('../features/marketing/legal/DataDeletionPage.tsx')) },
    ],
  },
  {
    lazy: page(() => import('./layouts/AuthLayout.tsx')),
    children: [
      { path: 'login', lazy: page(() => import('../features/auth/LoginPage.tsx')) },
      { path: 'signup', lazy: page(() => import('../features/auth/SignupPage.tsx')) },
      { path: 'forgot', lazy: page(() => import('../features/auth/ForgotPage.tsx')) },
      { path: 'reset', lazy: page(() => import('../features/auth/ResetPage.tsx')) },
      { path: 'verify', lazy: page(() => import('../features/auth/VerifyPage.tsx')) },
      { path: 'oauth/consent', lazy: page(() => import('../features/consent/ConsentPage.tsx')) },
    ],
  },
  {
    path: 'dashboard',
    lazy: page(() => import('./layouts/AppLayout.tsx')),
    children: [
      { index: true, lazy: page(() => import('../features/dashboard/OverviewPage.tsx')) },
      { path: 'accounts', lazy: page(() => import('../features/dashboard/AccountsPage.tsx')) },
      { path: 'platforms', lazy: page(() => import('../features/platforms/PlatformsPage.tsx')) },
      { path: 'platforms/:key', lazy: page(() => import('../features/platforms/PlatformPage.tsx')) },
      { path: 'activity', lazy: page(() => import('../features/dashboard/ActivityPage.tsx')) },
      { path: 'activity/:id', lazy: page(() => import('../features/dashboard/CallPage.tsx')) },
      { path: 'billing', lazy: page(() => import('../features/billing/BillingPage.tsx')) },
      { path: 'account', lazy: page(() => import('../features/account/AccountPage.tsx')) },
      { path: '*', Component: NotFoundPage },
    ],
  },
  {
    path: 'admin',
    lazy: page(() => import('./layouts/AdminLayout.tsx')),
    children: [
      { index: true, lazy: page(() => import('../features/admin/AdminOverviewPage.tsx')) },
      { path: 'users', lazy: page(() => import('../features/admin/AdminUsersPage.tsx')) },
      { path: 'users/:id', lazy: page(() => import('../features/admin/AdminUserPage.tsx')) },
      { path: 'connections', lazy: page(() => import('../features/admin/AdminConnectionsPage.tsx')) },
      { path: 'usage', lazy: page(() => import('../features/admin/AdminUsagePage.tsx')) },
      { path: 'calls', lazy: page(() => import('../features/admin/AdminCallsPage.tsx')) },
      { path: 'calls/:id', lazy: page(() => import('../features/admin/AdminCallPage.tsx')) },
      { path: 'billing', lazy: page(() => import('../features/admin/AdminBillingPage.tsx')) },
      { path: 'apps', lazy: page(() => import('../features/admin/AdminAppsPage.tsx')) },
      { path: 'system', lazy: page(() => import('../features/admin/AdminSystemPage.tsx')) },
      { path: '*', Component: NotFoundPage },
    ],
  },
  { path: '*', Component: SiteLayout, children: [{ path: '*', Component: NotFoundPage }] },
];
