#pragma once

#include <array>
#include <cstddef>
#include <cstdint>
#include <vector>

namespace kitchen_clock {

inline constexpr size_t PLAIN_CLOCK_WIDTH = 96;
inline constexpr size_t PLAIN_CLOCK_HEIGHT = 16;
inline constexpr size_t PLAIN_CLOCK_ROW_BYTES = PLAIN_CLOCK_WIDTH / 8;
using PlainClockBitmap = std::array<uint8_t, PLAIN_CLOCK_ROW_BYTES * PLAIN_CLOCK_HEIGHT>;

namespace plain_clock_detail {

// Five columns by seven rows, most significant used bit at the left.
inline constexpr uint8_t GLYPHS[11][7] = {
    {14, 17, 19, 21, 25, 17, 14},  // 0
    {4, 12, 4, 4, 4, 4, 14},      // 1
    {14, 17, 1, 2, 4, 8, 31},     // 2
    {30, 1, 1, 14, 1, 1, 30},     // 3
    {2, 6, 10, 18, 31, 2, 2},     // 4
    {31, 16, 16, 30, 1, 1, 30},   // 5
    {14, 16, 16, 30, 17, 17, 14}, // 6
    {31, 1, 2, 4, 8, 8, 8},       // 7
    {14, 17, 17, 14, 17, 17, 14}, // 8
    {14, 17, 17, 15, 1, 1, 14},   // 9
    {0, 0, 4, 0, 4, 0, 0},       // :
};

// Compact uppercase date labels. Each character is three columns by five rows.
inline constexpr uint8_t SMALL_LETTERS[26][5] = {
    {2, 5, 7, 5, 5},  // A
    {6, 5, 6, 5, 6},  // B
    {3, 4, 4, 4, 3},  // C
    {6, 5, 5, 5, 6},  // D
    {7, 4, 6, 4, 7},  // E
    {7, 4, 6, 4, 4},  // F
    {3, 4, 5, 5, 3},  // G
    {5, 5, 7, 5, 5},  // H
    {7, 2, 2, 2, 7},  // I
    {1, 1, 1, 5, 2},  // J
    {5, 5, 6, 5, 5},  // K
    {4, 4, 4, 4, 7},  // L
    {5, 7, 7, 5, 5},  // M
    {5, 7, 7, 7, 5},  // N
    {2, 5, 5, 5, 2},  // O
    {6, 5, 6, 4, 4},  // P
    {2, 5, 5, 7, 3},  // Q
    {6, 5, 6, 5, 5},  // R
    {3, 4, 2, 1, 6},  // S
    {7, 2, 2, 2, 2},  // T
    {5, 5, 5, 5, 7},  // U
    {5, 5, 5, 5, 2},  // V
    {5, 5, 7, 7, 5},  // W
    {5, 5, 2, 5, 5},  // X
    {5, 5, 2, 2, 2},  // Y
    {7, 1, 2, 4, 7},  // Z
};
inline constexpr uint8_t SMALL_DIGITS[10][5] = {
    {7, 5, 5, 5, 7},  // 0
    {2, 6, 2, 2, 7},  // 1
    {6, 1, 2, 4, 7},  // 2
    {6, 1, 2, 1, 6},  // 3
    {5, 5, 7, 1, 1},  // 4
    {7, 4, 6, 1, 6},  // 5
    {3, 4, 7, 5, 7},  // 6
    {7, 1, 2, 2, 2},  // 7
    {7, 5, 7, 5, 7},  // 8
    {7, 5, 7, 1, 6},  // 9
};
inline constexpr char WEEKDAYS[8][4] = {"---", "SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"};
inline constexpr char MONTHS[13][4] = {"---", "JAN", "FEB", "MAR", "APR", "MAY", "JUN",
                                         "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"};

constexpr void set_pixel(PlainClockBitmap &bitmap, size_t x, size_t y) {
  bitmap[y * PLAIN_CLOCK_ROW_BYTES + x / 8] |= static_cast<uint8_t>(0x80u >> (x % 8));
}

constexpr uint8_t small_glyph_row(char character, size_t row) {
  if (character >= 'A' && character <= 'Z') return SMALL_LETTERS[character - 'A'][row];
  if (character >= '0' && character <= '9') return SMALL_DIGITS[character - '0'][row];
  return character == '-' && row == 2 ? 7 : 0;
}

constexpr void small_text(PlainClockBitmap &bitmap, const char *text, size_t count,
                          size_t left, size_t top) {
  for (size_t index = 0; index < count; ++index)
    for (size_t row = 0; row < 5; ++row)
      for (size_t column = 0; column < 3; ++column)
        if (small_glyph_row(text[index], row) & (1u << (2 - column)))
          set_pixel(bitmap, left + index * 4 + column, top + row);
}

constexpr uint32_t crc32(const uint8_t *bytes, size_t size) {
  uint32_t crc = 0xFFFFFFFFu;
  for (size_t i = 0; i < size; ++i) {
    crc ^= bytes[i];
    for (unsigned bit = 0; bit < 8; ++bit)
      crc = (crc >> 1) ^ ((crc & 1) ? 0xEDB88320u : 0u);
  }
  return crc ^ 0xFFFFFFFFu;
}

inline void append_be32(std::vector<uint8_t> &out, uint32_t value) {
  for (unsigned shift : {24u, 16u, 8u, 0u})
    out.push_back(static_cast<uint8_t>(value >> shift));
}

inline void png_chunk(std::vector<uint8_t> &out, const char *type,
                      const uint8_t *data, size_t size) {
  append_be32(out, static_cast<uint32_t>(size));
  const size_t crc_start = out.size();
  for (unsigned i = 0; i < 4; ++i) out.push_back(static_cast<uint8_t>(type[i]));
  for (size_t i = 0; i < size; ++i) out.push_back(data[i]);
  const uint32_t checksum = crc32(out.data() + crc_start, size + 4);
  append_be32(out, checksum);
}

struct BitWriter {
  std::vector<uint8_t> bytes;
  uint32_t pending{0};
  unsigned count{0};

  BitWriter() { bytes.reserve(768); }

  void bits(uint32_t value, unsigned width) {
    pending |= value << count;
    count += width;
    while (count >= 8) {
      bytes.push_back(static_cast<uint8_t>(pending));
      pending >>= 8;
      count -= 8;
    }
  }

  void huffman(unsigned value, unsigned width) {
    unsigned reversed = 0;
    for (unsigned i = 0; i < width; ++i) {
      reversed = (reversed << 1) | (value & 1u);
      value >>= 1;
    }
    bits(reversed, width);
  }

  void symbol(unsigned value) {
    if (value <= 143) huffman(0x30u + value, 8);
    else if (value <= 255) huffman(0x190u + value - 144, 9);
    else if (value <= 279) huffman(value - 256, 7);
    else huffman(0xC0u + value - 280, 8);
  }

  void finish_bits() {
    if (count) bytes.push_back(static_cast<uint8_t>(pending));
    pending = count = 0;
  }
};

inline constexpr uint16_t LENGTH_BASE[29] = {
    3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27,
    31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258};
inline constexpr uint8_t LENGTH_EXTRA[29] = {
    0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2,
    2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0};
inline constexpr uint16_t DISTANCE_BASE[30] = {
    1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129,
    193, 257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097,
    6145, 8193, 12289, 16385, 24577};
inline constexpr uint8_t DISTANCE_EXTRA[30] = {
    0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6,
    6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13};

inline void write_match(BitWriter &writer, size_t length, size_t distance) {
  unsigned length_code = 0;
  while (length_code < 28 && LENGTH_BASE[length_code + 1] <= length) ++length_code;
  writer.symbol(257 + length_code);
  writer.bits(static_cast<unsigned>(length - LENGTH_BASE[length_code]), LENGTH_EXTRA[length_code]);
  unsigned distance_code = 0;
  while (distance_code < 29 && DISTANCE_BASE[distance_code + 1] <= distance) ++distance_code;
  writer.huffman(distance_code, 5);
  writer.bits(static_cast<unsigned>(distance - DISTANCE_BASE[distance_code]), DISTANCE_EXTRA[distance_code]);
}

// This source contains only 0/255 samples. Three adjacent samples therefore
// have eight possible hashes. Bound the candidate chain so rendering time is
// predictable even where a row has many long black runs.
inline unsigned sample_hash(const std::vector<uint8_t> &raw, size_t position) {
  return (raw[position] ? 4u : 0u) | (raw[position + 1] ? 2u : 0u) |
         (raw[position + 2] ? 1u : 0u);
}

inline std::vector<uint8_t> compress_rgb(const std::vector<uint8_t> &raw) {
  BitWriter writer;
  writer.bytes.push_back(0x78);
  writer.bytes.push_back(0x9C);  // Standard zlib header; no preset dictionary.
  writer.bits(3, 3);          // BFINAL=1, BTYPE=01 (fixed Huffman codes).
  std::array<int16_t, 8> heads{};
  heads.fill(-1);
  // The RGB scanlines and hash chains live on the heap, not the ESP loop stack.
  std::vector<int16_t> previous(raw.size(), -1);
  size_t position = 0;
  while (position < raw.size()) {
    size_t best_length = 0, best_distance = 0;
    const size_t limit = (raw.size() - position < 258) ? raw.size() - position : 258;
    if (limit >= 3) {
      int candidate = heads[sample_hash(raw, position)];
      for (unsigned searched = 0; candidate >= 0 && searched < 64; ++searched) {
        size_t length = 3;  // The hash is exact for these binary-valued samples.
        while (length < limit && raw[static_cast<size_t>(candidate) + length] == raw[position + length]) ++length;
        if (length > best_length) {
          best_length = length;
          best_distance = position - static_cast<size_t>(candidate);
          if (length == limit) break;
        }
        candidate = previous[static_cast<size_t>(candidate)];
      }
    }
    const size_t consumed = best_length >= 3 ? best_length : 1;
    if (best_length >= 3) write_match(writer, best_length, best_distance);
    else writer.symbol(raw[position]);
    for (size_t i = 0; i < consumed; ++i) {
      const size_t inserted = position + i;
      if (inserted + 2 < raw.size()) {
        const unsigned hash = sample_hash(raw, inserted);
        previous[inserted] = heads[hash];
        heads[hash] = static_cast<int16_t>(inserted);
      }
    }
    position += consumed;
  }
  writer.symbol(256);  // End of the final DEFLATE block.
  writer.finish_bits();
  uint32_t a = 1, b = 0;
  for (uint8_t value : raw) {
    a = (a + value) % 65521u;
    b = (b + a) % 65521u;
  }
  append_be32(writer.bytes, (b << 16) | a);
  return writer.bytes;
}

}  // namespace plain_clock_detail

// Packed one-bit rows, most significant bit first. HH:MM uses 2x 5x7 glyphs
// at the left; weekday and month/day use compact 3x5 labels at the right.
// Weekday follows ESPHome: Sunday=1 through Saturday=7.
// The outermost rows and columns remain black, with no decorative border.
constexpr PlainClockBitmap plain_clock_bitmap(uint8_t hour, uint8_t minute,
                                               uint8_t weekday, uint8_t month, uint8_t day) {
  hour %= 24;
  minute %= 60;
  if (weekday > 7) weekday = 0;
  if (month > 12) month = 0;
  if (day > 31) day = 0;
  const uint8_t glyphs[5] = {static_cast<uint8_t>(hour / 10), static_cast<uint8_t>(hour % 10), 10,
                             static_cast<uint8_t>(minute / 10), static_cast<uint8_t>(minute % 10)};
  PlainClockBitmap bitmap{};
  for (size_t index = 0; index < 5; ++index) {
    for (size_t row = 0; row < 7; ++row) {
      for (size_t column = 0; column < 5; ++column) {
        if (!(plain_clock_detail::GLYPHS[glyphs[index]][row] & (1u << (4 - column)))) continue;
        for (size_t dy = 0; dy < 2; ++dy) {
          for (size_t dx = 0; dx < 2; ++dx) {
            const size_t x = 1 + index * 12 + column * 2 + dx;
            const size_t y = 1 + row * 2 + dy;
            plain_clock_detail::set_pixel(bitmap, x, y);
          }
        }
      }
    }
  }
  const char month_day[6] = {plain_clock_detail::MONTHS[month][0], plain_clock_detail::MONTHS[month][1],
                             plain_clock_detail::MONTHS[month][2], ' ', static_cast<char>('0' + day / 10),
                             static_cast<char>('0' + day % 10)};
  plain_clock_detail::small_text(bitmap, plain_clock_detail::WEEKDAYS[weekday], 3, 74, 2);
  plain_clock_detail::small_text(bitmap, month_day, 6, 68, 9);
  return bitmap;
}

// RGB8 PNG matches the panel's working image path. Real LZ77 compression avoids
// the stored-block PNG variant which some panels acknowledge without drawing.
inline std::vector<uint8_t> plain_clock_png_bytes(uint8_t hour, uint8_t minute,
                                                 uint8_t weekday, uint8_t month, uint8_t day) {
  const auto bitmap = plain_clock_bitmap(hour, minute, weekday, month, day);
  constexpr size_t ROW_SIZE = PLAIN_CLOCK_WIDTH * 3 + 1;
  std::vector<uint8_t> raw(ROW_SIZE * PLAIN_CLOCK_HEIGHT, 0);
  for (size_t row = 0; row < PLAIN_CLOCK_HEIGHT; ++row) {
    for (size_t column = 0; column < PLAIN_CLOCK_WIDTH; ++column) {
      const uint8_t value = (bitmap[row * PLAIN_CLOCK_ROW_BYTES + column / 8] & (0x80u >> (column % 8))) ? 255 : 0;
      const size_t offset = row * ROW_SIZE + 1 + column * 3;
      raw[offset] = raw[offset + 1] = raw[offset + 2] = value;
    }
  }
  const auto compressed = plain_clock_detail::compress_rgb(raw);
  std::vector<uint8_t> png{137, 80, 78, 71, 13, 10, 26, 10};
  png.reserve(compressed.size() + 57);
  constexpr uint8_t HEADER[13] = {0, 0, 0, 96, 0, 0, 0, 16, 8, 2, 0, 0, 0};
  plain_clock_detail::png_chunk(png, "IHDR", HEADER, sizeof(HEADER));
  plain_clock_detail::png_chunk(png, "IDAT", compressed.data(), compressed.size());
  plain_clock_detail::png_chunk(png, "IEND", nullptr, 0);
  return png;
}

inline std::vector<uint8_t> plain_clock_png(uint8_t hour, uint8_t minute,
                                           uint8_t weekday, uint8_t month, uint8_t day) {
  return plain_clock_png_bytes(hour, minute, weekday, month, day);
}

}  // namespace kitchen_clock
