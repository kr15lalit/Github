# Monthly portfolio files added by hand

The monthly job reads 20 fund houses on its own. These others refuse automated visitors or
only show their files after clicks the job can't make, so their files have to be added by hand:

| Fund house | Where to find the file |
|---|---|
| HDFC | hdfcfund.com → Statutory disclosure → Portfolio → Monthly portfolio |
| ICICI Prudential | icicipruamc.com → Media center → Downloads → Disclosures → Monthly portfolio disclosures |
| Kotak Mahindra | kotakmf.com → Information → Forms and downloads → Portfolios |
| UTI | utimf.com → Downloads → Consolidate portfolio disclosure (all schemes) |
| Canara Robeco | canararobeco.com → Statutory disclosures → Scheme monthly portfolio |
| Tata | tatamutualfund.com → Schemes related → Portfolio |
| Bandhan | bandhanmutual.com → Downloads → Disclosures → Monthly portfolio |
| Invesco | invescomutualfund.com → Literature and form → Portfolio |
| Edelweiss | edelweissmf.com → Statutory → Portfolio of schemes |
| HSBC | assetmanagement.hsbc.co.in → Investor resources → Information library → Portfolios |
| Sundaram | sundarammutual.com → Disclosure → Portfolio report → Monthly portfolio |

Once a month (fund houses publish by about the 10th):

1. Download the fund house's **all schemes** monthly portfolio Excel (or zip) for the latest month,
   and the month before if you are adding a fund house for the first time (so changes can be shown).
2. On GitHub, open this folder and upload the file into a sub-folder named after the fund house,
   for example `HDFC/` or `ICICI Prudential/`.
   Keep the month in the file name, for example `HDFC Monthly Portfolio November 2026.xlsx`.

Uploading starts the "Kestrel — mutual fund holdings" job, which reads the file and updates the
site within about 15 minutes. Files older than three months can be deleted.
