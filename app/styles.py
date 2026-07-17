DARK_STYLE = """
QWidget {
    background-color: #080b10;
    color: #f5f7ff;
    font-family: Segoe UI;
    font-size: 13px;
}

QLabel, QCheckBox {
    background-color: transparent;
}

QFrame#Card {
    background-color: #111620;
    border: 1px solid #252c3a;
    border-radius: 12px;
}

QLabel#Title {
    font-size: 16px;
    font-weight: 700;
    letter-spacing: 1px;
}

QLabel#SectionTitle {
    color: #8d95a6;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1px;
}

QPushButton {
    background-color: #11c7ee;
    color: #001018;
    border: none;
    border-radius: 10px;
    padding: 12px;
    font-weight: 700;
}

QPushButton:hover {
    background-color: #35d8ff;
}

QPushButton#Secondary {
    background-color: #151b27;
    color: #dce7ff;
    border: 1px solid #2a3345;
}

QComboBox, QLineEdit, QTextEdit {
    background-color: #181e2c;
    border: 1px solid #30384c;
    border-radius: 8px;
    padding: 8px;
}

QTextEdit {
    padding: 10px;
}

QComboBox {
    padding-right: 38px;
}

QComboBox::drop-down {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 32px;
    border-left: 1px solid #30384c;
    border-top-right-radius: 8px;
    border-bottom-right-radius: 8px;
}

QComboBox::down-arrow {
    image: url(assets/icons/chevron-down-dark.svg);
    width: 12px;
    height: 8px;
}

QComboBox QAbstractItemView {
    background-color: #181e2c;
    color: #f5f7ff;
    border: 1px solid #30384c;
    selection-background-color: #11c7ee;
    selection-color: #001018;
    outline: none;
}

QPushButton#SwapButton {
    background-color: #151b27;
    color: #dce7ff;
    border: 1px solid #2a3345;
    font-family: "Segoe UI Symbol";
    font-size: 20px;
    padding: 0;
}

QPushButton#MicButton {
    background-color: transparent;
    border: none;
    border-radius: 8px;
    padding: 0;
}

QPushButton#MicButton:hover {
    background-color: rgba(17, 199, 238, 35);
}

QCheckBox {
    spacing: 8px;
}

QScrollArea {
    border: none;
}

QScrollBar:vertical {
    background: #080b10;
    width: 9px;
    margin: 2px 0 2px 0;
    border: none;
}

QScrollBar::handle:vertical {
    background: #2a3345;
    min-height: 40px;
    border-radius: 4px;
}

QScrollBar::handle:vertical:hover {
    background: #11c7ee;
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {
    height: 0;
    border: none;
    background: transparent;
}

QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {
    background: transparent;
}

QProgressBar {
    background-color: #151b27;
    border-radius: 6px;
    height: 10px;
}

QProgressBar::chunk {
    background-color: #11c7ee;
    border-radius: 6px;
}
"""

LIGHT_STYLE = """
QWidget {
    background-color: #f4f6fb;
    color: #111827;
    font-family: Segoe UI;
    font-size: 13px;
}

QLabel, QCheckBox {
    background-color: transparent;
}

QFrame#Card {
    background-color: white;
    border: 1px solid #d7dce8;
    border-radius: 12px;
}

QLabel#Title {
    font-size: 16px;
    font-weight: 700;
}

QLabel#SectionTitle {
    color: #6b7280;
    font-size: 11px;
    font-weight: 700;
}

QPushButton {
    background-color: #00bde8;
    color: #001018;
    border: none;
    border-radius: 10px;
    padding: 12px;
    font-weight: 700;
}

QPushButton#Secondary {
    background-color: #e9edf5;
    color: #111827;
    border: 1px solid #cbd3e1;
}

QComboBox, QLineEdit, QTextEdit {
    background-color: white;
    border: 1px solid #cbd3e1;
    border-radius: 8px;
    padding: 8px;
}

QTextEdit {
    padding: 10px;
}

QComboBox {
    padding-right: 38px;
}

QComboBox::drop-down {
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 32px;
    border-left: 1px solid #cbd3e1;
    border-top-right-radius: 8px;
    border-bottom-right-radius: 8px;
}

QComboBox::down-arrow {
    image: url(assets/icons/chevron-down-light.svg);
    width: 12px;
    height: 8px;
}

QComboBox QAbstractItemView {
    background-color: white;
    color: #111827;
    border: 1px solid #cbd3e1;
    selection-background-color: #00bde8;
    selection-color: #001018;
    outline: none;
}

QPushButton#SwapButton {
    background-color: #e9edf5;
    color: #111827;
    border: 1px solid #cbd3e1;
    font-family: "Segoe UI Symbol";
    font-size: 20px;
    padding: 0;
}

QPushButton#MicButton {
    background-color: transparent;
    border: none;
    border-radius: 8px;
    padding: 0;
}

QPushButton#MicButton:hover {
    background-color: rgba(0, 168, 207, 30);
}

QScrollBar:vertical {
    background: #f4f6fb;
    width: 9px;
    margin: 2px 0 2px 0;
    border: none;
}

QScrollBar::handle:vertical {
    background: #b8c2d3;
    min-height: 40px;
    border-radius: 4px;
}

QScrollBar::handle:vertical:hover {
    background: #00bde8;
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {
    height: 0;
    border: none;
    background: transparent;
}

QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {
    background: transparent;
}
"""
