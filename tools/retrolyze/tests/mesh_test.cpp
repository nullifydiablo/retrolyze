#include "../src/mesh.hpp"

#include <cstddef>
#include <exception>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>

// Read-only integration test against an export with independently traced rays.
int wmain(int argc, wchar_t** argv) {
    if (argc != 3) {
        std::cerr << "Usage: mesh_test MAP.mesh annotations.jsonl\n";
        return 2;
    }
    try {
        const rc::Mesh map{std::filesystem::path(argv[1])};
        std::ifstream rows{std::filesystem::path(argv[2])};
        if (!rows) throw std::runtime_error("Cannot open reference annotations");
        std::size_t frames = 0, count = 0, blocked = 0, visible = 0;
        std::string line;
        while (std::getline(rows, line)) {
            const auto row = rc::Json::parse(line);
            const auto& eye = row.at("camera_xyz");
            const auto& expected = row.at("rays");
            const auto& points = expected.at("points_xyz");
            const auto actual = map.analyze(eye, points);
            if (actual != expected) {
                std::cerr << "Mismatch at frame " << row.at("frame_id") << "\nExpected "
                          << expected.dump() << "\nGot " << actual.dump() << '\n';
                return 1;
            }
            rc::Json merged = rc::Json::array({eye});
            rc::Json results = rc::Json::array({true});
            for (auto it = points.begin(); it != points.end(); ++it) {
                const auto& flags = expected.at("groups").at(it.key()).at("clear");
                for (std::size_t i = 0; i < it->size(); ++i) {
                    merged.push_back(it->at(i));
                    results.push_back(flags.at(i));
                    ++count;
                    if (flags.at(i).get<bool>()) ++visible;
                    else ++blocked;
                }
            }
            const auto grouped = map.analyze(eye, {{"merged", merged}, {"empty", rc::Json::array()}});
            if (grouped.at("groups").at("merged").at("clear") != results ||
                grouped.at("groups").at("empty").at("any_visible") != false) {
                throw std::runtime_error("Order, empty group or zero-length ray check failed");
            }
            ++frames;
        }
        if (!rows.eof() || !frames || !blocked || !visible) {
            throw std::runtime_error("Expected both blocked and clear rays in a complete export");
        }
        std::cout << "Matched " << count << " rays across " << frames << " samples ("
                  << visible << " clear, " << blocked << " blocked)\n";
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
