#include "../ipixel_clock.h"

#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>

using kitchen_clock::Command;
using kitchen_clock::State;
static constexpr int64_t BASE_EPOCH = 1795782896;  // 2026-11-27 12:34:56 UTC

static void require(bool condition, const char *message) {
  if (!condition) throw std::runtime_error(message);
}

static esphome::ESPTime sample_time(int64_t epoch = BASE_EPOCH) {
  esphome::ESPTime value;
  value.hour = 12;
  value.minute = 34;
  value.second = 56;
  value.year = 2026;
  value.day_of_week = 6;
  value.month = 11;
  value.day_of_month = 27;
  value.timestamp = epoch;
  return value;
}

static std::vector<uint8_t> image_ack(uint8_t status, bool generic = false) {
  return {5, 0, static_cast<uint8_t>(generic ? 0 : 2),
          static_cast<uint8_t>(generic ? 0x80 : 0), status};
}

static std::vector<uint8_t> time_ack() {
  return {11, 0, 1, 0x80, 0x84, 34, 56, 0, 12, 1, 0};
}

static std::vector<uint8_t> drain(State &state) {
  std::vector<uint8_t> bytes;
  size_t fragments = 0;
  const size_t expected_fragments = (state.frozen_packet.size() + 19) / 20;
  while (state.image_has_data()) {
    const auto part = state.next_fragment();
    require(!part.empty() && part.size() <= 20, "Invalid GATT fragment size");
    bytes.insert(bytes.end(), part.begin(), part.end());
    ++fragments;
  }
  require(fragments == expected_fragments, "Fragment count does not match the image command length");
  return bytes;
}

static State ready() {
  State state;
  state.connect(0);
  state.ntp_sync(1);
  return state;
}

static std::vector<uint8_t> test_frozen_fragments() {
  auto state = ready();
  auto local = sample_time();
  state.begin_frame(local, 10);
  const auto frozen = state.frozen_packet;
  require(frozen.size() > 15 && frozen.size() <= 12 * 1024 + 15, "Invalid single-window image length");
  // The time source can move while the frame is being transmitted.
  local.hour = 23;
  local.minute = local.second = 59;
  local.timestamp += 100;
  const auto received = drain(state);
  require(received == frozen, "Fragments changed the frame in flight");
  require(state.frame_hour == 12 && state.frame_minute == 34 && state.frame_second == 56,
          "Frozen frame time changed");
  require(state.sending_epoch == BASE_EPOCH, "Frozen frame epoch changed");
  require(state.packet_offset == frozen.size(), "Not all frame bytes were queued");
  return received;
}

static void test_image_acknowledgements() {
  for (bool generic : {false, true}) {
    auto state = ready();
    state.begin_frame(sample_time(), 10);
    state.notification(image_ack(3, generic));
    require(!state.acknowledgement, "Accepted completion before any image bytes");
    drain(state);
    require(!state.acknowledgement, "Early completion was latched");
    state.notification(image_ack(1, generic));
    require(!state.acknowledgement, "Window ACK 1 completed the image");
    state.notification(time_ack());
    state.notification({5, 0, 4, 0x80, 1});
    state.notification({5, 0, 6, 1, 3});
    state.notification({4, 0, 2, 0, 3});
    require(!state.acknowledgement, "Unrelated or malformed ACK completed the image");
    state.notification(image_ack(3, generic));
    require(state.acknowledgement, "Final image ACK 3 was rejected");
    require(state.finish(30), "Completed image did not succeed");
    require(state.clock_confirmed && state.frames_confirmed == 1,
            "Image success was not recorded");
    require(state.last_frame_epoch == BASE_EPOCH, "Wrong confirmed frame epoch");
    require(state.awaiting == Command::NONE && state.frozen_packet.empty() && state.packet_offset == 0,
            "Completed transfer was not released");
  }
}

static void test_crc_failure() {
  auto state = ready();
  const auto local = sample_time();
  state.begin_frame(local, 10);
  state.next_fragment();
  state.notification(image_ack(0));
  require(state.image_error && !state.image_has_data(), "CRC failure did not stop upload");
  state.notification(image_ack(3));
  require(!state.finish(20), "CRC failure was accepted as success");
  require(!state.clock_confirmed && state.frames_confirmed == 0,
          "CRC failure confirmed a frame");
  require(!state.frame_due(local, 9999), "Failed image retried without backoff");
  require(state.frame_due(local, 10010), "Failed image did not become retryable");

  auto complete = ready();
  complete.begin_frame(local, 10);
  drain(complete);
  complete.notification(image_ack(0, true));
  complete.notification(image_ack(3, true));
  require(!complete.finish(20) && complete.frames_confirmed == 0,
          "A completion notification overrode a CRC failure");
}

static void test_ntp_and_reconnect() {
  State state;
  const auto local = sample_time();
  require(!state.frame_due(local, 0), "Disconnected image was due");
  state.connect(0);
  require(!state.time_due(local, 1) && !state.frame_due(local, 1),
          "A clock command was sent before an NTP callback");
  require(state.brightness_due(1), "Fixed brightness was incorrectly gated on NTP");
  state.ntp_sync(2);
  require(state.time_due(local, 3) && state.frame_due(local, 3), "NTP did not release the clock");
  auto invalid = local;
  invalid.valid = false;
  require(!state.frame_due(invalid, 3), "Invalid local time was rendered");
  state.begin_frame(local, 10);
  state.next_fragment();
  state.disconnect();
  require(!state.connected && !state.clock_confirmed && !state.image_has_data(),
          "Disconnect retained a usable transfer");
  require(state.awaiting == Command::NONE && state.frozen_packet.empty() && state.packet_offset == 0,
          "Disconnect did not release frozen transfer state");
  state.connect(20);
  require(state.time_requested && state.time_due(local, 21) && state.frame_due(local, 21),
          "Reconnect did not request time and a fresh frame");
  require(state.brightness_due(21), "Reconnect did not restore fixed brightness");
}

static void test_epoch_coalescing() {
  auto state = ready();
  auto local = sample_time();
  state.begin_frame(local, 10);
  drain(state);
  state.notification(image_ack(3));
  require(state.finish(20), "Initial frame failed");
  require(!state.frame_due(local, 21), "Same epoch rendered twice");
  // Missing intermediate minutes must not create a queue of obsolete frames.
  local.timestamp += 7 * 60;
  local.minute = 41;
  require(state.frame_due(local, 22), "New epoch was not rendered");
  state.begin_frame(local, 22);
  require(state.sending_epoch == BASE_EPOCH + 7 * 60 && state.frame_minute == 41,
          "Next frame did not use the latest available time");
  drain(state);
  state.notification(image_ack(3, true));
  require(state.finish(30), "Coalesced frame failed");
  require(!state.frame_due(local, 31), "Coalesced epoch remained pending");
  state.ntp_sync(32);
  require(state.frame_due(local, 33), "NTP correction did not refresh the current epoch");
}

static void test_time_sync_generation() {
  auto state = ready();
  state.begin(Command::TIME, 10);
  state.ntp_sync(11);
  state.notification(time_ack());
  require(state.finish(12) && state.panel_model == 0x84, "Time reply was not recognized");
  require(state.time_requested, "NTP event arriving during a write was lost");
  state.begin(Command::TIME, 13);
  state.notification(time_ack());
  require(state.finish(14) && !state.time_requested, "Time request did not settle");
}

static void test_operation_watchdog() {
  for (const auto command : {Command::TIME, Command::IMAGE, Command::BRIGHTNESS}) {
    auto state = ready();
    require(!state.operation_expired(50000), "Idle operation expired");
    state.begin(command, 100);
    require(!state.operation_expired(10099), "Operation expired before ten seconds");
    require(state.operation_expired(10100), "Operation did not expire at ten seconds");
    require(!state.finish(10100), "Expired unacknowledged operation succeeded");
    require(!state.operation_expired(20100), "Finished operation remained expired");

    constexpr uint32_t near_wrap = 0xFFFFFF00u;
    state.begin(command, near_wrap);
    require(!state.operation_expired(static_cast<uint32_t>(near_wrap + 9999u)),
            "Millisecond wrap caused premature expiry");
    require(state.operation_expired(static_cast<uint32_t>(near_wrap + 10000u)),
            "Millisecond wrap prevented expiry");
    state.disconnect();
    require(!state.operation_expired(static_cast<uint32_t>(near_wrap + 20000u)),
            "Disconnected operation remained expired");
  }
}

struct DisplayPackets {
  std::vector<uint8_t> seconds, minute, day, midnight_before, midnight_after;
};

static std::vector<uint8_t> complete_frame(State &state, const esphome::ESPTime &local, uint32_t now) {
  state.begin_frame(local, now);
  const auto packet = state.frozen_packet;
  require(drain(state) == packet, "Calendar frame did not transmit its frozen packet");
  state.notification(image_ack(3));
  require(state.finish(now + 1), "Calendar frame did not complete");
  return packet;
}

static DisplayPackets test_display_changes() {
  auto state = ready();
  auto local = sample_time();
  const auto first = complete_frame(state, local, 10);
  DisplayPackets result;

  ++local.timestamp;
  ++local.second;  // 12:34:56 -> 12:34:57
  require(!state.frame_due(local, 20), "Seconds-only change triggered an upload");
  result.seconds = complete_frame(state, local, 20);  // Explicitly regenerate to inspect its bytes.
  require(result.seconds == first, "Seconds-only change altered the actual displayed packet");

  local.timestamp = BASE_EPOCH + 3;
  local.second = 59;
  require(!state.frame_due(local, 25), "Second 59 triggered a same-minute upload");
  ++local.timestamp;
  local.minute = 35;
  local.second = 0;
  require(state.frame_due(local, 30), "59-to-00 minute rollover did not upload");
  result.minute = complete_frame(state, local, 30);
  require(result.minute != first, "Minute rollover retained the same packet");

  local = sample_time(BASE_EPOCH + 86400);
  local.day_of_week = 7;
  local.day_of_month = 28;
  require(state.frame_due(local, 40), "New day did not become due");
  result.day = complete_frame(state, local, 40);
  require(result.day != first, "Day/weekday change retained the same packet");

  auto midnight = ready();
  local = sample_time(1795823999);  // Friday 2026-11-27 23:59:59 UTC.
  local.hour = 23;
  local.minute = local.second = 59;
  result.midnight_before = complete_frame(midnight, local, 50);
  ++local.timestamp;
  local.hour = local.minute = local.second = 0;
  local.day_of_week = 7;
  local.day_of_month = 28;
  require(midnight.frame_due(local, 60), "Midnight did not request a new calendar frame");
  result.midnight_after = complete_frame(midnight, local, 60);
  require(result.midnight_after != result.midnight_before, "Midnight retained the old image");
  return result;
}

int main(int argc, char **argv) {
  try {
    const auto packet = test_frozen_fragments();
    test_image_acknowledgements();
    test_crc_failure();
    test_ntp_and_reconnect();
    test_epoch_coalescing();
    test_time_sync_generation();
    test_operation_watchdog();
    const auto display = test_display_changes();
    if (argc == 2) {
      std::ofstream output(argv[1], std::ios::binary);
      output.write(reinterpret_cast<const char *>(packet.data()), packet.size());
      require(output.good(), "Could not write image packet fixture");
      const auto save = [&](const char *suffix, const std::vector<uint8_t> &bytes) {
        std::ofstream next_output(std::string(argv[1]) + suffix, std::ios::binary);
        next_output.write(reinterpret_cast<const char *>(bytes.data()), bytes.size());
        require(next_output.good(), "Could not write calendar packet fixture");
      };
      save(".seconds", display.seconds);
      save(".minute", display.minute);
      save(".day", display.day);
      save(".midnight-before", display.midnight_before);
      save(".midnight-after", display.midnight_after);
    }
    std::cout << "PASS frozen fragments, ACK routing/finality, CRC failure, NTP gate, reconnect, minute coalescing, NTP generation, watchdog expiry/wrap, seconds/minute/day/midnight packets\n";
  } catch (const std::exception &error) {
    std::cerr << "FAIL " << error.what() << '\n';
    return 1;
  }
}
