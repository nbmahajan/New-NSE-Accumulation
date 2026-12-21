# Prepared dashboard metrics

Refresh analysis after importing reports. The first refresh prepares up to 120 trading sessions. Later refreshes rebuild from the earliest changed report date. Preparing a market file also prepares metrics if needed.

The exported ZIP includes the prepared metrics. Load the new ZIP on Render to use them there. Older ZIPs remain readable and use the original calculation path until metrics are prepared.

The previous code is preserved in the Git tag `before-prepared-metrics-4e7907b`. Prepared metrics add tables and settings without rewriting the raw reports. Keep a copy of the previous market ZIP as well if you want to restore the exact earlier data.

To undo the code change after it has been committed, revert the prepared-metrics commit and push the revert to the deployment branch. Render can then deploy the previous code. The old tag remains available for reference.
