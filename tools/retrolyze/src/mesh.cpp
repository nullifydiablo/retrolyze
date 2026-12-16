#include "mesh.hpp"

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <cstring>
#include <fstream>
#include <limits>
#include <memory>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace rc {
namespace {

using Vertex = std::array<float, 3>;
using Face = std::array<std::uint32_t, 3>;
using Vec = std::array<double, 3>;
constexpr std::size_t leaf_size = 8;
constexpr double endpoint_margin = 0.001;
constexpr double edge_tolerance = 1e-10;

static_assert(sizeof(Vertex) == 12 && sizeof(Face) == 12 &&
              std::numeric_limits<float>::is_iec559, "AWMH needs float32 and uint32 triples");

Vec position(const Json& value) {
    if (!value.is_array() || value.size() != 3) {
        throw std::invalid_argument("Expected an xyz position for mesh visibility");
    }
    Vec point{};
    for (std::size_t i = 0; i < point.size(); ++i) {
        if (!value.at(i).is_number() || !std::isfinite(value.at(i).get<double>())) {
            throw std::invalid_argument("Mesh visibility needs finite xyz coordinates");
        }
        point[i] = value.at(i).get<double>();
    }
    return point;
}

Vec subtract(const Vec& a, const Vec& b) {
    return {a[0] - b[0], a[1] - b[1], a[2] - b[2]};
}

Vec cross(const Vec& a, const Vec& b) {
    return {a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0]};
}

double dot(const Vec& a, const Vec& b) {
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
}

struct Segment {
    Vec start, direction;
    double length;

    // Two-sided Moller-Trumbore intersection, excluding coplanar or degenerate
    // triangles. Include shared edges to avoid gaps between neighboring faces.
    bool hits(const Vec& a, const Vec& b, const Vec& c) const {
        const Vec ab = subtract(b, a), ac = subtract(c, a);
        const Vec p = cross(direction, ac);
        const double det = dot(ab, p);
        const double scale = std::sqrt(dot(ab, ab) * dot(ac, ac));
        if (std::abs(det) <= 1e-12 * scale * length) return false;
        const Vec offset = subtract(start, a);
        const double u = dot(offset, p) / det;
        if (u < -edge_tolerance || u > 1 + 2 * edge_tolerance) return false;
        const Vec q = cross(offset, ab);
        const double v = dot(q, direction) / det;
        if (v < -edge_tolerance || u + v > 1 + edge_tolerance) return false;
        const double t = dot(q, ac) / det;
        return 0.0 < t && t < 1.0;
    }
};

struct Node {
    Vec low{}, high{};
    std::size_t first = 0, count = 0, left = 0, right = 0;

    bool intersects(const Segment& segment) const {
        double enter = 0.0, leave = 1.0;
        for (int i = 0; i < 3; ++i) {
            const double start = segment.start[i], delta = segment.direction[i];
            if (delta == 0.0) {
                if (start < low[i] || start > high[i]) return false;
            } else {
                double a = (low[i] - start) / delta;
                double b = (high[i] - start) / delta;
                if (a > b) std::swap(a, b);
                enter = std::max(enter, a);
                leave = std::min(leave, b);
                if (enter > leave) return false;
            }
        }
        return true;
    }
};

void read_exact(std::ifstream& in, void* dst, std::size_t bytes) {
    if (!in.read(static_cast<char*>(dst), static_cast<std::streamsize>(bytes))) {
        throw std::runtime_error("Could not read a complete AWMH mesh");
    }
}

} // namespace

struct Mesh::State {
    std::vector<Vertex> vertices;
    std::vector<Face> faces;
    std::vector<Node> tree;

    explicit State(const fs::path& path) {
        // The Windows x64 target and AWMH v1 both use little-endian scalars.
        std::ifstream in(path, std::ios::binary);
        if (!in) throw std::runtime_error("Could not open the selected .mesh file");
        char magic[4];
        std::uint32_t header[3];
        read_exact(in, magic, sizeof magic);
        read_exact(in, header, sizeof header);
        const std::uint64_t nv = header[1], nf = header[2];
        if (std::memcmp(magic, "AWMH", 4) != 0 || header[0] != 1 || !nv || !nf ||
            fs::file_size(path) != 16 + 12 * (nv + nf)) {
            throw std::runtime_error("Invalid AWMH v1 mesh header or size");
        }
        vertices.resize(nv);
        faces.resize(nf);
        read_exact(in, vertices.data(), vertices.size() * sizeof(Vertex));
        read_exact(in, faces.data(), faces.size() * sizeof(Face));
        for (const auto& vertex : vertices) {
            for (const float v : vertex) {
                if (!std::isfinite(v)) throw std::runtime_error("Nonfinite mesh vertex");
            }
        }
        for (const auto& face : faces) {
            for (const auto index : face) {
                if (index >= nv) throw std::runtime_error("Invalid mesh vertex index");
            }
        }
        tree.reserve(4 * ((faces.size() + leaf_size - 1) / leaf_size));
        build(0, faces.size());
    }

    Vec vertex(std::uint32_t index) const {
        const auto& v = vertices[index];
        return {v[0], v[1], v[2]};
    }

    std::size_t build(std::size_t first, std::size_t end) {
        Node node;
        node.low = node.high = vertex(faces[first][0]);
        for (auto i = first; i < end; ++i) {
            for (const auto id : faces[i]) {
                const auto v = vertex(id);
                for (int d = 0; d < 3; ++d) {
                    node.low[d] = std::min(node.low[d], v[d]);
                    node.high[d] = std::max(node.high[d], v[d]);
                }
            }
        }
        const auto extent = subtract(node.high, node.low);
        for (int d = 0; d < 3; ++d) {
            // The broad phase must also retain grazing triangle-edge rays.
            const double margin = (1.0 + extent[d]) * 4 * edge_tolerance;
            node.low[d] -= margin;
            node.high[d] += margin;
        }
        const auto index = tree.size();
        tree.push_back(node);
        if (end - first <= leaf_size) {
            tree[index].first = first;
            tree[index].count = end - first;
            return index;
        }
        // Median splits keep the recursion bounded even if many faces coincide.
        const auto axis = std::max_element(extent.begin(), extent.end()) - extent.begin();
        const auto center = [&](const Face& f) {
            return static_cast<double>(vertices[f[0]][axis]) +
                   vertices[f[1]][axis] + vertices[f[2]][axis];
        };
        const auto mid = first + (end - first) / 2;
        std::nth_element(faces.begin() + first, faces.begin() + mid, faces.begin() + end,
                         [&](const Face& a, const Face& b) { return center(a) < center(b); });
        const auto left = build(first, mid);
        const auto right = build(mid, end);
        tree[index].left = left;
        tree[index].right = right;
        return index;
    }

    bool blocked(std::size_t index, const Segment& segment) const {
        const auto& node = tree[index];
        if (!node.intersects(segment)) return false;
        if (!node.count) return blocked(node.left, segment) || blocked(node.right, segment);
        for (auto i = node.first; i < node.first + node.count; ++i) {
            const auto& face = faces[i];
            if (segment.hits(vertex(face[0]), vertex(face[1]), vertex(face[2]))) return true;
        }
        return false;
    }

    bool clear(Vec start, Vec end) const {
        const auto vector = subtract(end, start);
        const double length = std::sqrt(dot(vector, vector));
        if (!std::isfinite(length)) throw std::invalid_argument("Ray length is not finite");
        if (length <= 2 * endpoint_margin) return true;
        const double fraction = endpoint_margin / length;
        for (int i = 0; i < 3; ++i) {
            const double shift = vector[i] * fraction;
            start[i] += shift;
            end[i] -= shift;
        }
        const auto direction = subtract(end, start);
        return !blocked(0, {start, direction, std::sqrt(dot(direction, direction))});
    }
};

Mesh::Mesh(const fs::path& path) : state_(std::make_shared<State>(path)) {}

Json Mesh::analyze(const Json& camera_xyz, const Json& points_xyz) const {
    const auto eye = position(camera_xyz);
    if (!points_xyz.is_object() || points_xyz.empty()) {
        throw std::invalid_argument("Rays requested without sample groups");
    }
    Json groups = Json::object();
    bool any = false;
    for (auto it = points_xyz.begin(); it != points_xyz.end(); ++it) {
        if (it.key().find_first_not_of(" \t\r\n\v\f") == std::string::npos || !it->is_array()) {
            throw std::invalid_argument("Expected named arrays of xyz samples");
        }
        Json clear = Json::array();
        std::size_t visible = 0;
        for (const auto& point : *it) {
            const bool seen = state_->clear(eye, position(point));
            clear.push_back(seen);
            if (seen) ++visible;
        }
        groups[it.key()] = {{"clear", clear}, {"in_view", nullptr}, {"visible", clear},
                            {"any_visible", visible != 0}, {"visible_count", visible},
                            {"point_count", it->size()}};
        any = any || visible != 0;
    }
    return {{"groups", std::move(groups)}, {"any_visible", any}, {"fov_applied", false},
            {"points_xyz", points_xyz}};
}
} // namespace rc
