#pragma once

#include <cstdint>

namespace esphome {
// Only the ESPTime surface consumed by the actual transport header is stubbed.
struct ESPTime {
  uint8_t hour{0}, minute{0}, second{0};
  uint8_t day_of_week{1}, month{1}, day_of_month{1};
  uint16_t year{2026};
  int64_t timestamp{0};
  bool valid{true};
  bool is_valid() const { return valid; }
};
}  // namespace esphome
