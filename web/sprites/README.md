# Installation-local model artwork

Icons uploaded through the operator API are stored here and ignored by Git. A release ships no personal raster artwork or model-specific sprite sheets. Assign a filename through an alias's `sprite` metadata; the dashboard displays it without assuming the underlying model.

Put optional local CSS in ignored `custom/dashboard-theme.css`. Slot containers expose `data-sprite` and the `working` class for custom animation. This fixed CSS endpoint serves only that file; it never serves arbitrary custom files. Do not put secrets in a stylesheet or commit artwork without reviewing its rights and metadata.
