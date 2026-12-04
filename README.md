# site2mp4

Run the **site2mp4** workflow (Actions → Run workflow) with just the index URL. It produces `site2mp4-results.zip`:

```
videos/home.mp4        index page scroll-through
videos/about.mp4       main About page (found from the menu)
videos/dashboard.mp4   dashboard scroll-through + a few inner pages
screenshots/site/      30-50 most relevant public pages (every page if fewer exist)
screenshots/dashboard/ up to 30 dashboard pages (every page if fewer exist)
report.txt             what was found, skipped or failed
```

## Inputs
| Input | Notes |
|---|---|
| `url` | Index URL; may sit in a subfolder. Crawling stays inside that folder. |
| `mode` | mobile / desktop |
| `dashboard_url` | Optional. Blank = auto-detect (`dashboard/`, `admin/`, `backend/`, `portal/login.php`, links on the home page…) |
| `dashboard_user` / `dashboard_password` | Optional inputs. Blank = falls back to repo secrets `DASH_USER` / `DASH_PASS` |

**Password safety:** typed inputs are masked in logs but are visible in the run page to anyone with repo access. Use repo secrets if the repo is public. Results are an *artifact* (not a public Release) because dashboard screenshots are sensitive. Use a dedicated capture account, since the crawler only does GET requests and skips logout/delete/download/print/action links.

## Notes
- Dashboard login handles `email`/`identifier`/`username` + password forms. 2FA/OTP logins are not supported; use an account without 2FA.
- Dashboard pages needing an `?id=` are limited to 2 variants per page template, so the 30 slots show breadth.
- Tune ranges with env `SITE_MIN`, `SITE_MAX`, `DASH_MAX` in the workflow if needed.
