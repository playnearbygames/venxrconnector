import { Link } from 'react-router';
import { useMeta } from '../api/public.ts';
import { Logo } from '../components/BrandIcon.tsx';

export function Footer() {
  const { brand } = useMeta();
  return (
    <footer className="site-footer">
      <div className="container footer-grid">
        <div>
          <Link className="brand" to="/">
            <Logo />
            <span>{brand}</span>
          </Link>
          <p className="small muted footer-blurb">
            The MCP server for Meta Ads, Google Ads and more ad, analytics and commerce platforms. Use your accounts from Claude, ChatGPT, Cursor and any MCP
            client.
          </p>
        </div>
        <div>
          <b>Product</b>
          <Link to="/#product">Features</Link>
          <Link to="/#quickstart">Quickstart</Link>
          <Link to="/pricing">Pricing</Link>
          <Link to="/docs">Setup guides</Link>
          <Link to="/docs#tools">Tool list</Link>
        </div>
        <div>
          <b>Company</b>
          <Link to="/security">Security</Link>
          <Link to="/contact">Contact us</Link>
        </div>
        <div>
          <b>Legal</b>
          <Link to="/terms">Terms of service</Link>
          <Link to="/privacy">Privacy policy</Link>
          <Link to="/refunds">Cancellation &amp; refunds</Link>
          <Link to="/data-deletion">Data deletion</Link>
        </div>
      </div>
      <div className="container footer-base">
        <span suppressHydrationWarning>
          © {new Date().getFullYear()} {brand}. All prices in USD.
        </span>
        <span>Not affiliated with Meta Platforms, Inc., Google LLC or any other platform we connect to.</span>
      </div>
    </footer>
  );
}
