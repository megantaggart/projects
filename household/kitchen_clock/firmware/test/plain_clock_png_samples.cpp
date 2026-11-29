#include "../plain_clock_png.h"

#include <fstream>
#include <iostream>
#include <string>

int main(int argc, char **argv) {
  if (argc != 2) return 2;
  struct Sample {
    uint8_t hour, minute, weekday, month, day;
    const char *filename;
  };
  const Sample samples[] = {
      {12, 34, 6, 11, 27, "clock_friday.png"},
      {23, 59, 5, 12, 31, "clock_year_before.png"},
      {0, 0, 6, 1, 1, "clock_year_after.png"},
      {23, 59, 7, 10, 31, "clock_month_before.png"},
      {0, 0, 1, 11, 1, "clock_month_after.png"},
      {12, 34, 1, 11, 22, "clock_sun.png"},
      {12, 34, 2, 11, 23, "clock_mon.png"},
      {12, 34, 3, 11, 24, "clock_tue.png"},
      {12, 34, 4, 11, 25, "clock_wed.png"},
      {12, 34, 5, 11, 26, "clock_thu.png"},
      {12, 34, 6, 11, 27, "clock_fri.png"},
      {12, 34, 7, 11, 28, "clock_sat.png"},
  };
  for (const auto &sample : samples) {
    const auto png = kitchen_clock::plain_clock_png(
        sample.hour, sample.minute, sample.weekday, sample.month, sample.day);
    const std::string path = std::string(argv[1]) + "/" + sample.filename;
    std::ofstream output(path, std::ios::binary);
    output.write(reinterpret_cast<const char *>(png.data()), png.size());
    if (!output.good()) return 1;
    std::cout << sample.filename << ": " << png.size() << " bytes\n";
  }
}
