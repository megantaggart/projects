#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <vector>
#include "esphome/core/time.h"

// The panel accepts local calendar fields, not a UTC epoch or a timezone.
// Packet reference: DonKracho/ESPHome-component-iPixel-ble,
// docs/IPIXEL_COMMANDS_DEMYSTIFIED.md (see firmware/README.md).
namespace kitchen_clock {

inline std::vector<uint8_t> time_packet(const esphome::ESPTime &local) {
  return {8, 0, 0x01, 0x80, local.hour, local.minute, local.second, 0};
}

inline std::vector<uint8_t> clock_packet(const esphome::ESPTime &local,
                                         uint8_t style, bool format24, bool show_date) {
  // ESPTime: Sunday=1; iPixel: Monday=1, Sunday=7.
  const uint8_t iso_weekday = (local.day_of_week + 5) % 7 + 1;
  return {11, 0, 0x06, 0x01, style, static_cast<uint8_t>(format24),
          static_cast<uint8_t>(show_date), static_cast<uint8_t>(local.year - 2000),
          local.month, local.day_of_month, iso_weekday};
}

inline std::vector<uint8_t> brightness_packet(int percent) {
  return {5, 0, 0x04, 0x80, static_cast<uint8_t>(std::clamp(percent, 0, 100))};
}

enum class Command : uint8_t { NONE, TIME, CLOCK, BRIGHTNESS };

struct State {
  bool connected{false};
  bool ntp_received{false};
  bool clock_requested{true};
  bool clock_confirmed{false};
  bool acknowledgement{false};
  bool sample_valid{false};
  bool have_lux{false};
  bool have_brightness_attempt{false};
  Command awaiting{Command::NONE};
  uint32_t ntp_at{0};
  uint32_t sample_at{0};
  uint32_t last_sync_at{0};
  uint32_t last_brightness_at{0};
  uint32_t last_clock_attempt_at{0};
  uint32_t clock_retry_delay_ms{0};
  uint32_t brightness_retry_delay_ms{0};
  uint32_t request_generation{0};
  uint32_t sending_generation{0};
  int date_key{-1};
  int dst{-1};
  int sent_brightness{-1};
  int sending_brightness{3};
  float brightness{3.0f};

  void request_clock() {
    clock_requested = true;
    ++request_generation;
  }

  void connect(uint32_t now_ms) {
    connected = true;
    request_clock();
    clock_confirmed = false;
    sent_brightness = -1;
    have_brightness_attempt = false;
    clock_retry_delay_ms = 0;
    brightness_retry_delay_ms = 0;
    last_clock_attempt_at = now_ms;
  }

  void disconnect() {
    connected = false;
    clock_confirmed = false;
    request_clock();
    acknowledgement = false;
    awaiting = Command::NONE;
  }

  void ntp_sync(uint32_t now_ms) {
    ntp_received = true;
    ntp_at = now_ms;
    request_clock();
  }

  void sample(float lux, uint32_t now_ms) {
    sample_valid = std::isfinite(lux) && lux >= 0;
    if (!sample_valid) return;  // Hold the last brightness on a sensor fault.
    const float target = 3.0f + 77.0f * std::log1p(std::min(lux, 500.0f)) / std::log1p(500.0f);
    if (!have_lux) {
      brightness = target;
      have_lux = true;
    } else {
      const float seconds = static_cast<uint32_t>(now_ms - sample_at) / 1000.0f;
      brightness += (1.0f - std::exp(-seconds / 5.0f)) * (target - brightness);
    }
    sample_at = now_ms;
  }

  bool ambient_valid(uint32_t now_ms) const {
    return sample_valid && have_lux && static_cast<uint32_t>(now_ms - sample_at) <= 15000;
  }

  void tick(const esphome::ESPTime &local, uint32_t now_ms) {
    if (!ntp_received || !local.is_valid()) return;
    const int current_date = local.year * 10000 + local.month * 100 + local.day_of_month;
    const int current_dst = local.is_dst ? 1 : 0;
    if (date_key != current_date || dst != current_dst) {
      date_key = current_date;
      dst = current_dst;
      request_clock();
    }
    if (clock_confirmed && !clock_requested && static_cast<uint32_t>(now_ms - last_sync_at) >= 300000)
      request_clock();
  }

  bool clock_due(const esphome::ESPTime &local, uint32_t now_ms) const {
    return connected && static_cast<uint32_t>(now_ms - last_clock_attempt_at) >= clock_retry_delay_ms &&
           ntp_received && local.is_valid() &&
           local.year >= 2000 && local.year <= 2099 && local.second <= 59 && clock_requested;
  }

  bool brightness_due(uint32_t now_ms) const {
    const int desired = static_cast<int>(std::lround(brightness));
    return connected &&
           (!have_brightness_attempt || static_cast<uint32_t>(now_ms - last_brightness_at) >=
                                       std::max<uint32_t>(3000, brightness_retry_delay_ms)) &&
           (sent_brightness < 0 || std::abs(desired - sent_brightness) >= 2);
  }

  void begin(Command command, uint32_t now_ms) {
    awaiting = command;
    acknowledgement = false;
    if (command == Command::TIME || command == Command::CLOCK) last_clock_attempt_at = now_ms;
    if (command == Command::TIME) {
      clock_confirmed = false;
      sending_generation = request_generation;
    }
    if (command == Command::BRIGHTNESS) {
      sending_brightness = static_cast<int>(std::lround(brightness));
      last_brightness_at = now_ms;
      have_brightness_attempt = true;
    }
  }

  // Notifications are command-level acknowledgements. They do not measure
  // display latency or prove GPS/PPS-level phase accuracy.
  void notification(const std::vector<uint8_t> &bytes) {
    if (!connected || bytes.size() < 5 ||
        (static_cast<size_t>(bytes[0]) | (static_cast<size_t>(bytes[1]) << 8)) != bytes.size())
      return;
    if (awaiting == Command::TIME && bytes[2] == 0x01 && bytes[3] == 0x80 && bytes.size() >= 11)
      acknowledgement = true;
    if (awaiting == Command::CLOCK && bytes[2] == 0x06 && bytes[3] == 0x01 && bytes[4] == 1)
      acknowledgement = true;
    if (awaiting == Command::BRIGHTNESS && bytes[2] == 0x04 && bytes[3] == 0x80 && bytes[4] == 1)
      acknowledgement = true;
  }

  bool finish(uint32_t now_ms) {
    const bool success = connected && acknowledgement;
    if (success) {
      if (awaiting == Command::CLOCK) {
        clock_retry_delay_ms = 0;
        clock_confirmed = true;
        // A new SNTP/date/DST event while ACKs were in flight must survive.
        clock_requested = request_generation != sending_generation;
        last_sync_at = now_ms;
      }
      if (awaiting == Command::BRIGHTNESS) {
        brightness_retry_delay_ms = 0;
        sent_brightness = sending_brightness;
      }
    } else {
      // A failed best-effort BLE write must remain pending, without flooding.
      if (awaiting == Command::TIME || awaiting == Command::CLOCK) {
        last_clock_attempt_at = now_ms;
        clock_retry_delay_ms = 10000;
        clock_requested = true;
      }
      if (awaiting == Command::BRIGHTNESS) {
        last_brightness_at = now_ms;
        brightness_retry_delay_ms = 10000;
      }
    }
    awaiting = Command::NONE;
    return success;
  }
};

// Keep the custom state here: ESPHome 2026.11 emits typed YAML globals before
// user includes, so a custom class cannot be declared in that YAML section.
inline State panel_state{};

}  // namespace kitchen_clock
