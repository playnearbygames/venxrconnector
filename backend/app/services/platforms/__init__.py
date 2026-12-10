"""Every platform served by backend/tools/connectors (all of them except Meta and Google Ads, which have their own
tool services). Ported from Vajra v3 (modules/connectors).

- registry.py  what each platform is: name, kind, how people sign in, scopes, levels, the tool listing accounts
- signin.py    the sign-in flows: OAuth 2 consent and token exchange, X's OAuth 1.0a, Shopify's store app keys
- tokens.py    a valid token for a stored connection (renewed when needed) and the headers each connector call needs
- connect.py   state between the redirect and the callback, and saving a new connection with its accounts
- views.py     what the dashboard shows: the platform list and one platform's page (accounts, tools)
- oauth1.py    OAuth 1.0a request signing (X)

Adding a platform is a folder in backend/tools/connectors plus one Spec in registry.py; nothing else names it.
"""
