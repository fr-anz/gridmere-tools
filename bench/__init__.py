"""Offline benchmark for fish recognition, built from the game's own chart.

`sprite`   - loads the 25 sprites of `assets/sprites/` with their masks
`backgrounds` - background sources, split by source
`generate` - composites labelled images (the only manual work is reviewing mistakes)
`recognize` - the baseline recognizer under test
`evaluate` - metrics, breakdowns and failure sheets
"""
