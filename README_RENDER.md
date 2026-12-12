# Optional hosted copy

This project can also run as a hosted working copy through its existing Render and Google Drive setup. The local laptop copy remains the full market-history source. The hosted copy is intended for temporary phone access; market changes should be exported and saved to Drive before a hosted restart.

The Data centre provides the market-only ZIP export and, when configured, loading the saved Drive copy. Private holdings are stored separately and can be exported/restored with the private backup controls.

Keep the Render service's existing environment settings and allowed-origin/password configuration from the source project. The hosted runtime uses the platform-provided PORT; the local launcher uses 8766. Do not copy private passwords or Drive credentials into project files.
