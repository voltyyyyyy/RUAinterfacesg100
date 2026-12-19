// SDK realtime transport for the panel and passive codec for the legacy console.
#include <chrono>
#include <thread>
#include "sg100_device.h"
#include <algorithm>
#include <cmath>
#include <filesystem>
#include <memory>

static_assert(JOINT_COUNT == 11);
static bool configure(SG100Device& d, const char* directory, int left) {
    d.SetConfigSearchDir(directory);
    auto side = left ? SG100AngleMapHand::LEFT : SG100AngleMapHand::RIGHT;
    if (!d.SetAngleMapHand(side) || !d.ValidateAngleMap()) return false;
    auto map = d.GetAngleMapStatus();
    if (map.source != SG100AngleMapSource::V3 || map.hand != side ||
        !std::filesystem::equivalent(map.source_file,
            std::filesystem::path(directory) / "joint_angle_map_v3.0.json")) return false;
    return true;
}

static Hand_Control_t command(int joint, float degrees, const float* pose = nullptr) {
    Hand_Control_t cmd{};
    for (int i=0; i<JOINT_COUNT; ++i) {
        auto& j = cmd.joints[i];
        j.id = i+1;
        // MODE_NULL reports motor turns. Keep inactive joints in zero-output
        // joint space so their feedback cannot be mistaken for motor turns.
        j.mode = joint == 0 ? MODE_NULL : MODE_JOINT_POSITION;
        if (pose || j.id == joint) {
            // Match SG100ControllerSetPositions for absolute joint angles.
            j.position = pose ? pose[i] : degrees;
            j.p = SG100_Quant::encodePid(10.0f);
            j.i = SG100_Quant::encodePid(0.0f);
            j.d = SG100_Quant::encodePid(0.05f);
            j.output_limit = SG100_Quant::encodeOutLim(0.5f);
        }
    }
    return cmd;
}

static int decode(const Hand_Status_t& status, float* out) {
    // Negative status codes encode -(100 * fault category + joint ID).
    int stopped = 0;
    for (int i=0; i<JOINT_COUNT; ++i) {
        auto& j = status.joints[i];
        if (j.id != i+1) return -100 - (i+1);
        if (j.mode != MODE_NULL && j.mode != MODE_JOINT_POSITION) return -200 - j.id;
        if (std::abs(SG100_Quant::decodeCurQ(j.cur_q)) >= 1.0f ||
            std::abs(SG100_Quant::decodeCurD(j.cur_d)) >= 1.0f) return -300 - j.id;
        stopped += j.mode == MODE_NULL;
        out[i] = j.position;
    }
    if (stopped && stopped != JOINT_COUNT) return -400;
    return stopped ? 2 : 1;
}

struct Codec {
    Hand_Status_t status{};
    bool received = false;
    SG100Device device{"skydive-passive"};
    ~Codec() { device.Stop(); }
};

extern "C" Codec* sg_open(const char* directory, int left) noexcept {
    try {
        auto c = std::make_unique<Codec>();
        auto& d = c->device;
        if (!configure(d, directory, left)) return nullptr;
        d.RegisterHandStatusCallback([p=c.get()](const Hand_Status_t& s) {
            p->status = s;
            p->received = true;
        });
        if (!d.InitPassiveRS485() || !d.Start()) return nullptr;
        return c.release();
    } catch (...) { return nullptr; }
}

extern "C" void sg_close(Codec* c) { delete c; }

// -2 selects joint feedback with zero gains and zero output, -1 queries status, 0 stops all joints, 1..11 moves only the selected joint.
extern "C" int sg_encode(Codec* c, int joint, float degrees, uint8_t* out) noexcept {
    try {
        auto& d = c->device;
        if (joint < -2 || joint > JOINT_COUNT || d.PassiveHasTxBytes()) return -1;
        if (joint == -1) {
            if (!d.RequestHandStatus()) return -1;
        } else {
            if (!d.SetHandControl(command(joint, degrees))) return -1;
        }
        std::vector<uint8_t> bytes;
        if (!d.PassiveGetTxBytes(bytes) || bytes.size() != (joint == -1 ? 10 : 186) ||
            bytes[5] != (joint == -1 ? CMD_REALTIME_GET_STATUS : CMD_REALTIME_CTRL)) return -1;
        std::copy(bytes.begin(), bytes.end(), out);
        return bytes.size();
    } catch (...) { return -1; }
}

extern "C" int sg_decode(Codec* c, uint8_t* bytes, int n, float* out) noexcept {
    try {
        c->received = false;
        if (!c->device.PassiveInjectRxBytes(bytes, n)) return -1;
        if (!c->received) return 0;
        return decode(c->status, out);
    } catch (...) { return -1; }
}

// SDK owns the serial port, frame scheduling and status cache.
using namespace std::chrono_literals;
extern "C" SG100Device* sg_native_open(const char* directory, int left, const char* port) noexcept {
    try {
        auto d = std::make_unique<SG100Device>("SG100");
        SG100Config config;
        config.port = port;
        if (!configure(*d, directory, left) || !d->SetConfig(config) || !d->Init())
            return nullptr;
        return d.release();
    } catch (...) { return nullptr; }
}

extern "C" int sg_native_start(SG100Device* d) noexcept {
    try {
        if (!d->Start()) return 0;
        // Initialize the SDK cache before resuming cyclic transmission.
        return d->SetHandControl(command(0, 0)) && d->SwitchToRealtimeMode() &&
               d->SetHandControl(command(-2, 0));
    } catch (...) { return 0; }
}

extern "C" int sg_native_set(SG100Device* d, int joint, float degrees) noexcept {
    try { return d->SetHandControl(command(joint, degrees)); }
    catch (...) { return 0; }
}

extern "C" int sg_native_pose(SG100Device* d, const float* pose) noexcept {
    try { return d->SetHandControl(command(-2, 0, pose)); }
    catch (...) { return 0; }
}

extern "C" int sg_native_read(SG100Device* d, float* out) noexcept {
    try {
        const auto before = d->GetStatusRecvCount();
        const auto deadline = std::chrono::steady_clock::now() + 80ms;
        while (std::chrono::steady_clock::now() < deadline) {
            if (d->GetStatusRecvCount() != before)
                return decode(d->GetCachedHandStatus(), out);
            std::this_thread::sleep_for(1ms);
        }
        return 0;
    } catch (...) { return -1; }
}

extern "C" int sg_native_close(SG100Device* d, int started) noexcept {
    std::unique_ptr<SG100Device> device(d);
    if (!started) return 1;
    try {
        if (!d->SetHandControl(command(0, 0))) return 0;
        float q[JOINT_COUNT];
        for (int i=0; i<4; ++i)
            if (sg_native_read(d, q) == 2) return 1;
    } catch (...) {}
    return 0;
}
