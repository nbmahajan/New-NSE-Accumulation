# Prepared dashboard metrics

Refresh analysis after importing reports. The first local refresh prepares up to 120 trading sessions. Later refreshes rebuild from the earliest changed report date. Preparing a market file also prepares metrics if needed.

The compact ZIP displays the latest 45 trading sessions on Render. It retains up to 109 cash sessions and 50 derivatives sessions for calculation warm-up. This preserves the existing 65-session delivery activity calculation and the 1D and 5D comparisons across the displayed window. Local raw history remains intact.

Load the newly prepared ZIP on Render to use the compact copy. Older ZIPs remain readable with their original retention settings. Keep a backup of the previous ZIP until the new copy has been verified.

The previous code is preserved in the Git tag `before-prepared-metrics-4e7907b`. Prepared metrics add tables and settings without rewriting the raw reports. Keep a copy of the previous market ZIP as well if you want to restore the exact earlier data.

To undo the code change after it has been committed, revert the prepared-metrics commit and push the revert to the deployment branch. Render can then deploy the previous code. The old tag remains available for reference.
