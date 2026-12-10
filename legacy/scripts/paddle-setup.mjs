// Creates the Starter / Pro / Agency products and their monthly + yearly USD prices in Paddle,
// then prints the PADDLE_PRICE_* lines to paste into .env.
//
//   npm run paddle:setup            (uses PADDLE_API_KEY and PADDLE_ENV from .env)
//
// Safe to re-run: products that already exist (same name) are reused, and prices are only created
// when that product has no active price for the interval yet.
import 'dotenv/config';

const env = process.env.PADDLE_ENV === 'production' ? 'production' : 'sandbox';
const base = env === 'production' ? 'https://api.paddle.com' : 'https://sandbox-api.paddle.com';
const key = process.env.PADDLE_API_KEY;
if (!key) {
  console.error('Set PADDLE_API_KEY in .env first (Paddle → Developer tools → Authentication).');
  process.exit(1);
}

const PLANS = [
  { id: 'starter', name: 'venxr Starter', description: '1,000 MCP tool calls per month, 3 ad accounts', month: 2900, year: 29000 },
  { id: 'pro', name: 'venxr Pro', description: '5,000 MCP tool calls per month, 10 ad accounts', month: 7900, year: 79000 },
  { id: 'agency', name: 'venxr Agency', description: '25,000 MCP tool calls per month, 30 ad accounts', month: 19900, year: 199000 },
];

async function api(method, path, body) {
  const res = await fetch(base + path, {
    method,
    headers: { authorization: `Bearer ${key}`, 'content-type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  });
  const json = await res.json();
  if (!res.ok) throw new Error(`${method} ${path}: ${JSON.stringify(json.error ?? json)}`);
  return json.data;
}

const existing = await api('GET', '/products?status=active&per_page=200&include=prices');
const lines = [];
for (const plan of PLANS) {
  let product = existing.find((p) => p.name === plan.name);
  if (!product) {
    product = await api('POST', '/products', { name: plan.name, description: plan.description, tax_category: 'saas' });
    product.prices = [];
    console.log(`created product ${plan.name} (${product.id})`);
  }
  for (const interval of ['month', 'year']) {
    let price = (product.prices ?? []).find((p) => p.status === 'active' && p.billing_cycle?.interval === interval);
    if (!price) {
      price = await api('POST', '/prices', {
        product_id: product.id,
        description: `${plan.name} (${interval === 'month' ? 'monthly' : 'yearly'})`,
        name: interval === 'month' ? 'Monthly' : 'Yearly',
        unit_price: { amount: String(plan[interval]), currency_code: 'USD' },
        billing_cycle: { interval, frequency: 1 },
        tax_mode: 'account_setting',
      });
      console.log(`created ${interval}ly price for ${plan.name} (${price.id})`);
    }
    lines.push(`PADDLE_PRICE_${plan.id.toUpperCase()}_${interval.toUpperCase()}=${price.id}`);
  }
}

console.log(`\nAdd these to .env (${env}):\n\n${lines.join('\n')}\n`);
