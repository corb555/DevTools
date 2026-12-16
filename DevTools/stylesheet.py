# --- START OF UPDATED stylesheet.py ---

from pathlib import Path
from string import Template
from tempfile import TemporaryDirectory
from xml.etree import ElementTree

HIGHLIGHT_PROFILE = (
    "QLabel {"
    "  background-color: #3b444f;"
    "  color: #f0f3f6;"
    "  border: 1px solid #4f5a67;"
    "  border-radius: 5px;"
    "  padding: 3px 8px;"
    "  font-weight: 600;"
    "  font-size: 13px;"
    "}"
)
STYLE_COLORS = {
    # Core Surfaces
    "bg": "#18191b",
    "panel_bg": "#222426",
    "panel_subtle": "#282a2d",
    "control_bg": "#1c1d1f",
    "control_focus_bg": "#222427",

    # Borders
    "border": "#34373a",
    "border_subtle": "#2a2c2f",
    "border_light": "#44474c",

    # Text
    "text": "#d8dcde",
    "text_muted": "#c4c9cc",
    "deselected": "#b6b9ba",

    # Interactive / Buttons
    "button_bg": "#313438",
    "button_border": "#3d4146",
    "hover_bg": "#3b3f44",
    "pressed_bg": "#26282b",

    # Muted Dark Slate Accent (Low saturation, neutral steel)
    # Replaces the vibrant #4a7bb0 to prevent visual color bias
    "accent": "#434b56",           # Low-chroma slate gray
    "accent_hover": "#525c6a",     # Subtle lighter slate
    "accent_pressed": "#353c45",
    "accent_text": "#eef2f5",
    "primary": "#4d5d73",


    # Destructive / Danger
    "danger_bg": "#3d2222",
    "danger_hover": "#4f2a2a",
    "danger_text": "#e57373",

    # Tabs & Segmented Controls
    "tab_active": "#434b56",
    "tab_active_edge": "#606b7a",   # Clean, subtle hairline highlight

    # Shared build/job status colors (Subdued )
    "status_complete":  "#5c8a66", #"#6b9374",
    "status_active":  "#4672a3", #"#7d8b9b",
    "status_upcoming": "#858b92",
    "status_failed": "#b85353",

    "hero_bg": "#1f2329",
    "hero_border": "#3d4754",
}

HIGHLIGHT_TAB_COLORS = {
    "normal": {"background": "#313438", "text": "#c5cbd1", "border": "#3b3e42"},
    "hover": {"background": "#3b3f44", "text": "#f0f2f5", "border": "#464a50"},
    # Matches the muted slate tab_active:
    "selected": {"background": "#434b56", "text": "#f5f7fa", "border": "#525c6a", "edge": "#606b7a"},
    "disabled": {"background": "#222426", "text": "#5c6268", "border": "#2a2c2f"},
}

APP_STYLE_TEMPLATE = Template("""
            /* ---------------------------------------------------------
             * LandWeaver Modern Dark Pro Theme
             * --------------------------------------------------------- */

            QWidget {
                font-family: -apple-system, ".AppleSystemUIFont", "SF Pro Text", "Segoe UI", sans-serif;
                font-size: 12px;
                color: $text;
            }

            /* Containers */
            QGroupBox {
                font-weight: 600;
                font-size: 11px;
                text-transform: uppercase;
                letter-spacing: 0.5px;
                border: 1px solid $border_subtle;
                border-radius: 6px;
                margin-top: 10px;
                padding-top: 8px;
                background: $panel_bg;
                color: $text_muted;
            }

            QGroupBox::title {
                subcontrol-origin: margin;
                left: 10px;
                padding: 0 4px;
                color: $text_muted;
            }

            QLabel {
                color: $text;
            }

            /* Status Badges */
            QLabel[buildStatus="complete"] { color: $status_complete; font-weight: 600; }
            QLabel[buildStatus="active"]   { color: $status_active;   font-weight: 600; }
            QLabel[buildStatus="upcoming"] { color: $status_upcoming; }
            QLabel[buildStatus="failed"]   { color: $status_failed;   font-weight: 600; }

            QLabel#navigationSectionHint,
            QLabel#configPathLabel {
                color: $text_muted;
                font-size: 11px;
            }

            QLabel#configPathLabel {
                font-style: italic;
            }

            QLabel#imagePreviewLabel {
                background: $bg;
                color: $text;
                border: none;
            }

            QStatusBar#mainStatusBar {
                background: $panel_bg;
                color: $text;
                font-size: 12px;
                font-weight: 500;
                padding: 3px 8px;
                border-top: 1px solid $border_subtle;
            }

            QStatusBar#mainStatusBar::item {
                border: none;
            }

            /* ---------------------------------------------------------
             * Modern Form Inputs (Soft fills, inset appearance)
             * --------------------------------------------------------- */
            QLineEdit,
            QPlainTextEdit {
                background: $control_bg;
                color: $text;
                border: 1px solid $border;
                border-radius: 5px;
                padding: 4px 8px;
                font-size: 12px;
                selection-background-color: $accent;
                selection-color: $text;
            }

            QLineEdit:hover,
            QPlainTextEdit:hover {
                border-color: $border_light;
            }

            QLineEdit:focus,
            QPlainTextEdit:focus {
                background: $control_focus_bg;
                border: 1px solid $accent;
            }

            QLineEdit:disabled,
            QPlainTextEdit:disabled {
                background: $pressed_bg;
                color: $text_muted;
                border-color: $border_subtle;
            }

            /* ---------------------------------------------------------
             * Pop-up Combos (Seamless native-style dropdowns)
             * --------------------------------------------------------- */
            QComboBox {
                background: $control_bg;
                color: $text;
                border: 1px solid $border;
                border-radius: 5px;
                padding: 3px 24px 3px 8px;
                font-size: 12px;
                selection-background-color: $accent;
                selection-color: $text;
            }

            QComboBox:hover {
                border-color: $border_light;
                background: $panel_subtle;
            }

            QComboBox:focus {
                border: 1px solid $accent;
            }

            QComboBox:disabled {
                background: $pressed_bg;
                color: $text_muted;
                border-color: $border_subtle;
            }

            /* Primary YAML section navigation: visually distinct from fields. */
            QComboBox#sectionHeroCombo {
                background: $accent;
                color: $accent_text;
                border: 1px solid $tab_active_edge;
                font-weight: 600;
                font-size: 13px;
            }

            QComboBox#sectionHeroCombo:hover {
                background: $accent_hover;
                border-color: $tab_active_edge;
            }

            QComboBox#sectionHeroCombo:focus {
                border-color: $accent_text;
            }

            QComboBox#sectionHeroCombo:disabled {
                background: $pressed_bg;
                color: $text_muted;
                border-color: $border_subtle;
            }

            QComboBox::drop-down {
                subcontrol-origin: padding;
                subcontrol-position: center right;
                width: 24px;
                border: none;
                background: transparent;
            }
            
            QComboBox::down-arrow {
                image: url("$combo_arrow_path");
                width: 14px;
                height: 9px;
            }
            QComboBox QAbstractItemView {
                background: $panel_bg;
                color: $text;
                border: 1px solid $border;
                border-radius: 6px;
                padding: 4px;
                selection-background-color: $accent;
                selection-color: $accent_text;
                outline: 0;
            }

            /* ---------------------------------------------------------
             * Buttons & Hierarchy
             * --------------------------------------------------------- */
            QPushButton {
                background: $button_bg;
                color: $text;
                border: 1px solid $button_border;
                border-radius: 5px;
                padding: 4px 11px;
                font-weight: 500;
            }
            
            QPushButton:hover {
                background: $hover_bg;
                border-color: $border_light;
            }
            
            QPushButton:pressed {
                background: $pressed_bg;
                border-color: $border;
            }

            QPushButton:focus {
                border-color: $accent;
            }

            QPushButton:disabled {
                background: $pressed_bg;
                color: $text_muted;
                border-color: $border_subtle;
            }

            /* Primary Action Button  */
            QPushButton#previewButton,
            QPushButton#saveButton,
            QPushButton#fullRenderButton,
            QPushButton[primary="true"] {
                background: $primary;
                border: 1px solid $primary;
                color: $accent_text;
                font-weight: 600;
            }

            QPushButton#previewButton:hover,
            QPushButton#saveButton:hover,
            QPushButton#fullRenderButton:hover,
            QPushButton[primary="true"]:hover {
                background: $accent_hover;
                border-color: $accent_hover;
            }

            QPushButton#previewButton:pressed,
            QPushButton#saveButton:pressed,
            QPushButton#fullRenderButton:pressed,
            QPushButton[primary="true"]:pressed {
                background: $accent_pressed;
            }

            QPushButton[primary="true"]:disabled {
                background: $pressed_bg;
                color: $text_muted;
                border-color: $border_subtle;
            }
            QPushButton[primary="true"]:focus:enabled {
                border-color: $primary;
            }

            /* Destructive Action Button (Delete) */
            QPushButton#deleteButton,
            QPushButton[destructive="true"] {
                background: transparent;
                border: 1px solid $border;
                color: $text_muted;
            }

            QPushButton#deleteButton:hover,
            QPushButton[destructive="true"]:hover {
                background: $danger_bg;
                border-color: $danger_text;
                color: $danger_text;
            }

            /* ---------------------------------------------------------
             * Progress Bar
             * --------------------------------------------------------- */
            QProgressBar {
                border: 1px solid $border;
                border-radius: 4px;
                background: $control_bg;
                color: $text;
                font-size: 11px;
                font-weight: 600;
                text-align: center;
                min-height: 14px;
            }

            QProgressBar::chunk {
                background: $accent;
                border-radius: 3px;
            }

            /* ---------------------------------------------------------
             * Sliders
             * --------------------------------------------------------- */
            QSlider::groove:horizontal {
                height: 4px;
                background: $border;
                border-radius: 2px;
            }

            QSlider::sub-page:horizontal {
                background: $accent;
                border-radius: 2px;
            }

            QSlider::add-page:horizontal {
                background: $control_bg;
                border-radius: 2px;
            }

            QSlider::handle:horizontal {
                background: #f0f2f5;
                border: 1px solid #c0c4cc;
                width: 14px;
                height: 14px;
                margin: -5px 0;
                border-radius: 7px;
            }

            QSlider::handle:horizontal:hover {
                background: #ffffff;
                border-color: $accent;
            }

            /* ---------------------------------------------------------
             * Tables & Inspectors
             * --------------------------------------------------------- */
            QTableWidget,
            QTableView {
                background-color: $control_bg;
                alternate-background-color: $panel_bg;
                color: $text;
                gridline-color: $border_subtle;
                border: 1px solid $border;
                border-radius: 5px;
                selection-background-color: $accent;
                selection-color: $accent_text;
                outline: 0;
            }

            QTableWidget::item,
            QTableView::item {
                padding: 3px 6px;
                border: none;
            }

            QTableWidget::item:hover,
            QTableView::item:hover {
                background: $hover_bg;
            }

            QHeaderView::section {
                background-color: $panel_bg;
                color: $text_muted;
                padding: 4px 6px;
                border: none;
                border-bottom: 1px solid $border;
                font-weight: 600;
                font-size: 11px;
            }

            QTableCornerButton::section {
                background-color: $panel_bg;
                border: none;
                border-bottom: 1px solid $border;
            }

            /* ---------------------------------------------------------
             * Segmented Tab Bar
             * --------------------------------------------------------- */
            QTabBar::tab {
                background: $button_bg;
                color: $deselected;
                border: 1px solid $border;
                border-right: none;
                padding: 4px 14px;
                font-weight: 500;
            }

            QTabBar::tab:first {
                border-top-left-radius: 5px;
                border-bottom-left-radius: 5px;
            }

            QTabBar::tab:last {
                border-right: 1px solid $border;
                border-top-right-radius: 5px;
                border-bottom-right-radius: 5px;
            }

            QTabBar::tab:hover:!selected {
                background: $hover_bg;
                color: $text;
            }

            QTabBar::tab:selected {
                background: $tab_active;
                color: #ffffff;
                border-color: $tab_active;
                border-top: 1px solid $tab_active_edge;
                font-weight: 600;
            }

            /* ---------------------------------------------------------
             * Accordion / Collapsible Section Headers
             * --------------------------------------------------------- */
            QToolButton {
                border: 1px solid $border_subtle;
                border-radius: 5px;
                background-color: $panel_subtle;
                color: $text;
                font-weight: 600;
                font-size: 11px;
                letter-spacing: 0.6px;
                text-transform: uppercase;
                padding: 4px 8px;
                text-align: left;
            }

            QToolButton:hover {
                background-color: $hover_bg;
                border-color: $border_light;
            }

            QToolButton:pressed {
                background-color: $pressed_bg;
            }

            /* ---------------------------------------------------------
             * Compact YAML settings editor (left pane only)
             * Keep fonts, YAML text area, and preview sizing unchanged.
             * --------------------------------------------------------- */
            QWidget#yamlSettingsEditorSide QLineEdit {
                padding: 2px 8px;
                min-height: 18px;
                max-height: 24px;
            }

            QWidget#yamlSettingsEditorSide QComboBox {
                padding: 1px 24px 1px 8px;
                min-height: 20px;
                max-height: 24px;
            }

            QWidget#yamlSettingsEditorSide QToolButton {
                padding: 2px 8px;
            }

            /* ---------------------------------------------------------
             * Modern Minimal Scrollbars (Mac-like)
             * --------------------------------------------------------- */
            QScrollBar:vertical {
                background: transparent;
                width: 7px;
                margin: 0px;
            }

            QScrollBar::handle:vertical {
                background: $border;
                min-height: 24px;
                border-radius: 3px;
            }

            QScrollBar::handle:vertical:hover {
                background: $accent;
            }

            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
            QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
                background: transparent;
                border: none;
                height: 0px;
            }

            QScrollBar:horizontal {
                background: transparent;
                height: 7px;
                margin: 0px;
            }

            QScrollBar::handle:horizontal {
                background: $border;
                min-width: 24px;
                border-radius: 3px;
            }

            QScrollBar::handle:horizontal:hover {
                background: $accent;
            }

            QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
            QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
                background: transparent;
                border: none;
                width: 0px;
            }
""")

# Derived assets live only for this process. Never modify the original Lucide SVG.
_COMBO_ARROW_TEMP = TemporaryDirectory(prefix="geoframework_combo_")


def _tinted_combo_arrow(source_path: Path, color: str, output_path: Path) -> Path:
    """Create a theme-tinted copy of a Lucide SVG for Qt stylesheets.

    Args:
        source_path: Unmodified Lucide SVG in the installed resources directory.
        color: Theme color used for the chevron stroke.
        output_path: Destination for the generated, temporary SVG.

    Returns:
        Path to the derived icon consumed by the Qt stylesheet.

    Raises:
        FileNotFoundError: If the packaged SVG resource is missing.
        ValueError: If the resource is not an SVG document.
    """
    tree = ElementTree.parse(source_path)
    root = tree.getroot()
    if root.tag.rsplit("}", 1)[-1] != "svg":
        raise ValueError(f"Combobox arrow resource is not an SVG: {source_path}")

    # Lucide icons normally use stroke=currentColor. Handle both inherited
    # strokes and explicitly black path strokes without recoloring 'none'.
    root.set("color", color)
    for node in root.iter():
        stroke = node.get("stroke")
        if stroke is not None and stroke.lower() != "none":
            node.set("stroke", color)
        style = node.get("style")
        if style and "stroke:" in style:
            declarations = []
            for declaration in style.split(";"):
                if ":" in declaration:
                    key, value = declaration.split(":", 1)
                    if key.strip() == "stroke" and value.strip().lower() != "none":
                        declaration = f"{key}:{color}"
                declarations.append(declaration)
            node.set("style", ";".join(declarations))
    tree.write(output_path, encoding="utf-8", xml_declaration=True)
    return output_path


_COMBO_ARROW_SOURCE = Path(__file__).resolve().parent / "resources" / "icons" / "chevron-down.svg"
_COMBO_ARROW_PATH = _tinted_combo_arrow(
    _COMBO_ARROW_SOURCE, STYLE_COLORS["text_muted"],
    Path(_COMBO_ARROW_TEMP.name) / "chevron-down.svg",
)
APP_STYLE = APP_STYLE_TEMPLATE.substitute(
    STYLE_COLORS, combo_arrow_path=_COMBO_ARROW_PATH.as_posix()
)


# High-contrast foregrounds and subdued backgrounds for explicit job outcomes.
JOB_STATUS_COLORS = {
    'ready': ('#d8dcde', '#282a2d', '#555b62'),
    'running': ('#c0ddff', '#26384b', '#4672a3'),
    'success': ('#c3efca', '#233d2a', '#5c8a66'),
    'failed': ('#ffd0d0', '#422626', '#b85353'),
    'warning': ('#ffe0a3', '#403522', '#ae8746'),
    'cancelled': ('#e0e2e5', '#34363a', '#858b92'),
}


def set_job_status(label, state: str, message: str) -> None:
    """Present an explicit job outcome in a consistent, readable banner.

    Args:
        label: Qt label used for the job status.
        state: Presentation state from JOB_STATUS_COLORS.
        message: Human-readable operation outcome.
    """
    foreground, background, border = JOB_STATUS_COLORS[state]
    prefix = {'ready': 'Ready', 'running': 'In progress', 'success': 'Success',
              'failed': 'Failed', 'warning': 'Review required',
              'cancelled': 'Cancelled'}[state]
    label.setText(f'{prefix} — {message}')
    label.setStyleSheet(
        f'color: {foreground}; background: {background}; '
        f'border: 1px solid {border}; border-radius: 5px; '
        'padding: 8px 12px; font-size: 15px; font-weight: 600;'
    )


def set_primary_action(button, primary: bool = True) -> None:
    """Apply the primary button style, refreshing Qt's property selector.

    Args:
        button: Qt push button to style.
        primary: Whether this is the current primary action.
    """
    if button.property('primary') != primary:
        button.setProperty('primary', primary)
        button.style().unpolish(button)
        button.style().polish(button)
        button.update()
