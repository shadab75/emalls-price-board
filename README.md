# Emalls Price Board

The price comparison page of one product: every shop's offer, the cheapest one highlighted and the price spread.

| Command | What it does |
| :-- | :-- |
| `npm ci` | install the exact versions from `package-lock.json` |
| `npm run test:coverage` | unit tests with Vitest, coverage report in `coverage/` |
| `npm run build` | production build in `dist/` |
| `npx playwright test --project=chromium` | e2e tests against the already built `dist/` (served by `vite preview`) |

The build writes the commit it was built from into `<meta name="build-commit">`; on GitHub Actions the e2e tests
check that the served page was built from the commit under test.
CI cache validation: documentation-only update.
