#pragma once

#include <algorithm>
#include <cstdint>
#include <vector>
#include "esphome/core/time.h"
#include "plain_clock_png.h"

// The ESP draws the clock itself; native panel faces add unwanted decorations.
namespace kitchen_clock {

inline constexpr int BRIGHTNESS_PERCENT = 50;
inline constexpr size_t BLE_FRAGMENT_BYTES = 20;

inline std::vector<uint8_t> time_packet(const esphome::ESPTime &local) {
  return {8, 0, 0x01, 0x80, local.hour, local.minute, local.second, 0};
}

inline std::vector<uint8_t> brightness_packet(int percent) {
  return {5, 0, 0x04, 0x80, static_cast<uint8_t>(std::clamp(percent, 0, 100))};
}

inline void append_le32(std::vector<uint8_t> &out, uint32_t value) {
  for (unsigned shift = 0; shift < 32; shift += 8)
    out.push_back(static_cast<uint8_t>(value >> shift));
}

inline std::vector<uint8_t> image_packet(const std::vector<uint8_t> &png) {
  const size_t size = png.size() + 15;
  std::vector<uint8_t> packet;
  packet.reserve(size);
  packet.insert(packet.end(), {static_cast<uint8_t>(size), static_cast<uint8_t>(size >> 8),
                               0x02, 0x00, 0x00});
  append_le32(packet, static_cast<uint32_t>(png.size()));
  append_le32(packet, plain_clock_detail::crc32(png.data(), png.size()));
  // Image format 0, live slot 0: show immediately without saving to flash.
  packet.insert(packet.end(), {0, 0});
  packet.insert(packet.end(), png.begin(), png.end());
  return packet;
}

enum class Command : uint8_t { NONE, TIME, IMAGE, BRIGHTNESS };

struct State {
  bool connected{false};
  bool ntp_received{false};
  bool clock_confirmed{false};
  bool time_requested{true};
  bool acknowledgement{false};
  bool image_error{false};
  bool have_brightness_attempt{false};
  Command awaiting{Command::NONE};
  uint32_t ntp_at{0};
  uint32_t time_generation{0};
  uint32_t sending_generation{0};
  uint32_t last_time_attempt_at{0};
  uint32_t time_retry_delay_ms{0};
  uint32_t last_frame_attempt_at{0};
  uint32_t frame_retry_delay_ms{0};
  uint32_t last_brightness_at{0};
  uint32_t brightness_retry_delay_ms{0};
  uint32_t frames_confirmed{0};
  uint32_t operation_started_at{0};
  uint32_t last_transfer_ms{0};
  uint32_t sending_png_crc{0};
  int64_t last_frame_epoch{-1};
  int64_t sending_epoch{-1};
  uint8_t frame_hour{0}, frame_minute{0}, frame_second{0};
  uint8_t panel_model{0};
  uint16_t image_ack_opcode{0};
  int sent_brightness{-1};
  int sending_brightness{BRIGHTNESS_PERCENT};
  int brightness{BRIGHTNESS_PERCENT};
  std::vector<uint8_t> frozen_packet;
  size_t packet_offset{0};

  void connect(uint32_t now_ms) {
    connected = true;
    clock_confirmed = false;
    time_requested = true;
    ++time_generation;
    sent_brightness = -1;
    have_brightness_attempt = false;
    time_retry_delay_ms = frame_retry_delay_ms = brightness_retry_delay_ms = 0;
    last_frame_epoch = -1;
    acknowledgement = image_error = false;
    awaiting = Command::NONE;
    frozen_packet.clear();
    packet_offset = 0;
  }

  void disconnect() {
    connected = false;
    clock_confirmed = false;
    acknowledgement = image_error = false;
    awaiting = Command::NONE;
    frozen_packet.clear();
    packet_offset = 0;
  }

  void ntp_sync(uint32_t now_ms) {
    ntp_received = true;
    ntp_at = now_ms;
    time_requested = true;
    ++time_generation;
    // Render the corrected time even if this second was already displayed.
    last_frame_epoch = -1;
  }

  bool time_valid(const esphome::ESPTime &local) const {
    return ntp_received && local.is_valid() && local.year >= 2000 &&
           local.year <= 2099 && local.second <= 59;
  }

  bool time_due(const esphome::ESPTime &local, uint32_t now_ms) const {
    return connected && time_valid(local) && time_requested &&
           static_cast<uint32_t>(now_ms - last_time_attempt_at) >= time_retry_delay_ms;
  }

  bool frame_due(const esphome::ESPTime &local, uint32_t now_ms) const {
    return connected && time_valid(local) &&
           (last_frame_epoch < 0 || static_cast<int64_t>(local.timestamp) / 60 != last_frame_epoch / 60) &&
           static_cast<uint32_t>(now_ms - last_frame_attempt_at) >= frame_retry_delay_ms;
  }

  bool brightness_due(uint32_t now_ms) const {
    return connected && sent_brightness != brightness &&
           (!have_brightness_attempt ||
            static_cast<uint32_t>(now_ms - last_brightness_at) >=
                std::max<uint32_t>(3000, brightness_retry_delay_ms));
  }

  // Also bounds a missing GATT write-completion callback inside fragmentation.
  bool operation_expired(uint32_t now_ms) const {
    return connected && awaiting != Command::NONE &&
           static_cast<uint32_t>(now_ms - operation_started_at) >= 10000;
  }

  void begin(Command command, uint32_t now_ms) {
    awaiting = command;
    operation_started_at = now_ms;
    acknowledgement = false;
    image_error = false;
    if (command == Command::TIME) {
      last_time_attempt_at = now_ms;
      sending_generation = time_generation;
    }
    if (command == Command::BRIGHTNESS) {
      sending_brightness = brightness;
      last_brightness_at = now_ms;
      have_brightness_attempt = true;
    }
  }

  void begin_frame(const esphome::ESPTime &local, uint32_t now_ms) {
    begin(Command::IMAGE, now_ms);
    last_frame_attempt_at = now_ms;
    sending_epoch = local.timestamp;
    frame_hour = local.hour;
    frame_minute = local.minute;
    frame_second = local.second;
    frozen_packet = image_packet(plain_clock_png(local.hour, local.minute, local.day_of_week,
                                                local.month, local.day_of_month));
    sending_png_crc = static_cast<uint32_t>(frozen_packet[9]) |
                      (static_cast<uint32_t>(frozen_packet[10]) << 8) |
                      (static_cast<uint32_t>(frozen_packet[11]) << 16) |
                      (static_cast<uint32_t>(frozen_packet[12]) << 24);
    packet_offset = 0;
  }

  bool image_has_data() const {
    return connected && !image_error && packet_offset < frozen_packet.size();
  }

  std::vector<uint8_t> next_fragment() {
    const size_t end = std::min(packet_offset + BLE_FRAGMENT_BYTES, frozen_packet.size());
    std::vector<uint8_t> fragment(frozen_packet.begin() + packet_offset, frozen_packet.begin() + end);
    packet_offset = end;
    return fragment;
  }

  void notification(const std::vector<uint8_t> &bytes) {
    if (!connected || bytes.size() < 5 ||
        (static_cast<size_t>(bytes[0]) | (static_cast<size_t>(bytes[1]) << 8)) != bytes.size())
      return;
    if (awaiting == Command::TIME && bytes[2] == 0x01 && bytes[3] == 0x80 && bytes.size() >= 11) {
      panel_model = bytes[4];
      acknowledgement = true;
    }
    if (awaiting == Command::BRIGHTNESS && bytes[2] == 0x04 && bytes[3] == 0x80 && bytes[4] == 1)
      acknowledgement = true;
    // Some firmware uses generic 00 80 image replies rather than echoing 02 00.
    if (awaiting == Command::IMAGE && bytes.size() == 5 &&
        ((bytes[2] == 0x02 && bytes[3] == 0x00) ||
         (bytes[2] == 0x00 && bytes[3] == 0x80))) {
      image_ack_opcode = static_cast<uint16_t>(bytes[2]) | (static_cast<uint16_t>(bytes[3]) << 8);
      if (bytes[4] == 3 && packet_offset == frozen_packet.size()) acknowledgement = true;
      if (bytes[4] == 0) image_error = true;
    }
  }

  bool finish(uint32_t now_ms) {
    const bool success = connected && acknowledgement && !image_error;
    if (awaiting == Command::TIME) {
      time_retry_delay_ms = success ? 0 : 10000;
      if (success) time_requested = time_generation != sending_generation;
    }
    if (awaiting == Command::IMAGE) {
      last_transfer_ms = static_cast<uint32_t>(now_ms - last_frame_attempt_at);
      frame_retry_delay_ms = success ? 0 : 10000;
      if (success) {
        last_frame_epoch = sending_epoch;
        clock_confirmed = true;
        ++frames_confirmed;
      }
      frozen_packet.clear();
      packet_offset = 0;
    }
    if (awaiting == Command::BRIGHTNESS) {
      brightness_retry_delay_ms = success ? 0 : 10000;
      if (success) sent_brightness = sending_brightness;
    }
    awaiting = Command::NONE;
    return success;
  }
};

inline State panel_state{};

}  // namespace kitchen_clock
