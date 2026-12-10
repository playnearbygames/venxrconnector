-- Connections to every platform served by backend/tools/connectors, not only Meta and Google Ads.
alter table connections drop constraint if exists connections_platform_check;
alter table connections add constraint connections_platform_check check (platform in (
  'meta', 'google',
  'dv360', 'cm360', 'sa360', 'amazon_ads', 'microsoft_ads', 'linkedin_ads', 'snapchat_ads', 'x_ads',
  'pinterest_ads', 'trade_desk', 'chatgpt_ads', 'flipkart_ads', 'doubleverify', 'appsflyer', 'adjust', 'ga4',
  'adobe_analytics', 'search_console', 'ahrefs', 'shopify'
));
