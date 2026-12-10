import express, { type NextFunction, type Request, type Response } from 'express';
import cookieParser from 'cookie-parser';
import { config, googleConfigured, googleToolkitEnabled, metaConfigured, metaToolkitEnabled } from './config.js';
import { pool } from './db.js';
import { migrate } from './migrate.js';
import { mcpRouter } from './mcp/route.js';
import { loadUser, webRouter, webhookRouter } from './routes/web.js';
import { authRouter } from './routes/auth.js';
import { oauthRouter } from './routes/oauth.js';
import { oauthServerRouter } from './oauthServer.js';
import { startToolHelpers, stopToolHelpers } from './metaMcpProcess.js';
import { billingConfigured } from './plans.js';
import { purgeOldCalls } from './usage.js';

const app = express();
app.set('trust proxy', 1); // correct protocol/IP behind Render, Railway, Fly, nginx, etc.
app.disable('x-powered-by');
app.use((_req, res, next) => {
  res.setHeader('X-Content-Type-Options', 'nosniff');
  res.setHeader('Referrer-Policy', 'strict-origin-when-cross-origin');
  res.setHeader('X-Frame-Options', 'DENY');
  if (config.isProd) res.setHeader('Strict-Transport-Security', 'max-age=31536000; includeSubDomains');
  next();
});

// Raw-body routes (signature checks) before any parser.
app.use(webhookRouter());
// MCP OAuth 2.1 authorization server: /.well-known/*, /register, /authorize, /token, /revoke.
app.use(oauthServerRouter());
// MCP endpoint: authenticates by OAuth bearer token or link secret, needs no cookies.
app.use(mcpRouter());

app.use(cookieParser());
app.use(loadUser);
app.use(authRouter());
app.use(webRouter());
app.use(oauthRouter());

app.use((err: unknown, _req: Request, res: Response, _next: NextFunction) => {
  console.error('[http] unhandled', err);
  if (!res.headersSent) res.status(500).send('Something went wrong');
});

async function main() {
  if (process.env.SKIP_MIGRATIONS !== 'true') await migrate();
  const server = app.listen(config.port, () => {
    console.log(`${config.company.name} Ads MCP listening on ${config.baseUrl} (port ${config.port})`);
    console.log(`  Meta: ${metaConfigured() ? 'configured' : 'NOT configured'} | Google Ads: ${config.enableGoogle ? (googleConfigured() ? 'configured' : 'enabled but NOT configured') : 'disabled'}`);
    console.log(`  Tools: meta ${metaToolkitEnabled() ? 'full toolkit' : 'built-in only'} | google ${config.enableGoogle && googleToolkitEnabled() ? 'full toolkit' : 'built-in only'}`);
    console.log(`  Billing: ${config.billingProvider === 'dodo' ? `Dodo Payments (${config.dodo.env})` : config.billingProvider === 'revenuecat' ? 'RevenueCat' : `Paddle (${config.paddle.env})`} · ${billingConfigured() ? 'ready' : `NOT configured (set ${({ dodo: 'DODO_*', revenuecat: 'REVENUECAT_*', paddle: 'PADDLE_*' })[config.billingProvider]} in .env)`}`);
    console.log(`  MCP server URL (OAuth): ${config.baseUrl}/mcp`);
    startToolHelpers().catch((err) => console.error('[tools] start failed', err));
  });
  const purge = setInterval(() => purgeOldCalls().catch((e) => console.error('[purge]', e)), 24 * 3600_000);
  purge.unref();
  const shutdown = () => {
    stopToolHelpers();
    server.close(() => pool.end().then(() => process.exit(0)));
  };
  process.on('SIGTERM', shutdown);
  process.on('SIGINT', shutdown);
}

main().catch((err) => {
  console.error(err);
  process.exit(1);
});
