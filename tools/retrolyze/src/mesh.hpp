#pragma once

#include "replay.hpp"
#include <memory>

namespace rc {

// Immutable after construction. A single map is shared by all decode workers.
class Mesh {
public:
    explicit Mesh(const fs::path& path);
    Json analyze(const Json& camera_xyz, const Json& points_xyz) const;

private:
    struct State;
    std::shared_ptr<const State> state_;
};

} // namespace rc
