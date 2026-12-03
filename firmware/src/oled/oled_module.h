#pragma once

#include <Arduino.h>

// ── Lifecycle ─────────────────────────────────────────────────────────────
// Call once from setup() after Wire.begin(); returns true if the display
// is detected and initialised.
bool oledInit();

// ── Rendering ─────────────────────────────────────────────────────────────
// Redraw the display for the current GPS state.
void updateOLED(bool hasFreshFix);
