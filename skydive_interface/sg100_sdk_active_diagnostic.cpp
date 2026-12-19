// Active diagnostic bridge. Start may send cached zero-degree targets; NOT read-only. No motion API.
#include "sg100_device.h"
#include <chrono>
#include <cstdint>
#include <memory>
#include <mutex>

using Clock = std::chrono::steady_clock;

struct Reader {
    std::mutex mutex;
    Hand_Status_t latest{};
    Clock::time_point updated{};
    bool seen = false;
    SG100Device device{"skydive-active-diagnostic"};
    Reader() { device.RegisterHandStatusCallback([this](const Hand_Status_t& s) { std::lock_guard<std::mutex> g(mutex); latest = s; updated = Clock::now(); seen = true; }); }
    ~Reader() { device.Stop(); }

};

extern "C" int sg_diag_joint_count() noexcept { return JOINT_COUNT; }

extern "C" void* sg_diag_create(const char* port, unsigned long baud) noexcept {
    if (!port || !*port || !baud) return nullptr;
    try {
        auto r = std::make_unique<Reader>();
        SG100Config config;
        config.port = port;
        config.baudrate = baud;
        if (!r->device.SetConfig(config)) return nullptr;
        return r.release();
    } catch (...) { return nullptr; }
}

extern "C" int sg_diag_start(void* p) noexcept {
    if (!p) return -1;
    try {
        auto* r = static_cast<Reader*>(p);
        if (r->device.IsRunning()) return -1;
        { std::lock_guard<std::mutex> g(r->mutex); r->seen = false; }
        if (!r->device.Init()) { r->device.Stop(); return -1; } if (!r->device.Start()) { r->device.Stop(); return -1; } return 0;
    } catch (...) { return -1; }
    }


// Disconnect is not a hardware emergency stop. Calls on a handle must be serialized.
extern "C" int sg_diag_disconnect(void* p) noexcept {
    if (!p) return -1;
    try { auto* r = static_cast<Reader*>(p); r->device.Stop(); std::lock_guard<std::mutex> g(r->mutex); r->seen = false; return 0; } catch (...) { return -1; }
    }

    extern "C" void sg_diag_destroy(void* p) noexcept { delete static_cast<Reader*>(p); }

    // 0: snapshot; 1: no callback yet; -1: invalid input or error. Not a readiness signal.
    extern "C" int sg_diag_snapshot(void* p, std::uint8_t* ids, std::uint8_t* modes, float* positions, int n, std::uint64_t* age_ms) noexcept {
        if (!p || !ids || !modes || !positions || !age_ms || n < JOINT_COUNT) return -1;
        try {
            auto* r = static_cast<Reader*>(p);
            std::lock_guard<std::mutex> g(r->mutex);
            if (!r->seen) return 1;
            for (int i = 0; i < JOINT_COUNT; ++i) { ids[i] = r->latest.joints[i].id; modes[i] = r->latest.joints[i].mode; positions[i] = r->latest.joints[i].position; }
            *age_ms = static_cast<std::uint64_t>(std::chrono::duration_cast<std::chrono::milliseconds>(Clock::now() - r->updated).count());
            return 0;
        } catch (...) { return -1; }
    }

    
