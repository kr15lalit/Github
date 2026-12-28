# Monthly portfolio files added by hand

A few fund houses (HDFC, Kotak) refuse automated visitors, so the monthly job can't download
their files. To include them, once a month:

1. Open the fund house's monthly portfolio page in your browser
   (HDFC: hdfcfund.com → Statutory disclosure → Portfolio → Monthly;
   Kotak: kotakmf.com → Information → Forms and downloads → Portfolios).
2. Download the "all schemes" monthly portfolio Excel (or zip) for the latest month.
3. On GitHub, open this folder, make a sub-folder named after the fund house
   (e.g. `HDFC`, `Kotak Mahindra`) and upload the file there.
   Keep the month in the file name, e.g. `HDFC Monthly Portfolio November 2026.xlsx`.

The next run of "Kestrel — mutual fund holdings" picks the file up. Files older than three
months can be deleted.
