// 四种角色共享一个无状态的直通处理器。宿主控制、通信和线程只属于控制器。
#include "pluginterfaces/base/ibstream.h"
#include "pluginterfaces/vst/ivstaudioprocessor.h"
#include "pluginterfaces/vst/ivsteditcontroller.h"
#include "pluginterfaces/vst/ivstmessage.h"

#include <atomic>
#include <cstring>
#include <new>

Steinberg::Vst::IEditController* createController(int role);

namespace {
using namespace Steinberg;
using namespace Steinberg::Vst;

constexpr int32 kRoles = 4;
constexpr int32 kClasses = 2 * kRoles;
constexpr char kVendor[] = "LiveRemote";
constexpr char kVersion[] = "1.0.1";

// 工程文件用 CID 找回插件。前四项为效果器，后四项为对应控制器，顺序与角色号一致。
struct ClassEntry {
    TUID id;
    const char* name;
};

constexpr ClassEntry kEntries[kClasses] = {
    {INLINE_UID(0x6D42B2F0, 0x7ECA4A90, 0x8B4E413B, 0xF423B100), "LiveRemote Chat"},
    {INLINE_UID(0x6D42B2F0, 0x7ECA4A90, 0x8B4E413B, 0xF423B101), "LiveRemote Wet"},
    {INLINE_UID(0x6D42B2F0, 0x7ECA4A90, 0x8B4E413B, 0xF423B102), "LiveRemote Dry"},
    {INLINE_UID(0x6D42B2F0, 0x7ECA4A90, 0x8B4E413B, 0xF423B103), "LiveRemote Horn"},
    {INLINE_UID(0x6D42B2F0, 0x7ECA4A90, 0x8B4E413B, 0xF423B200), "LiveRemote Chat Controller"},
    {INLINE_UID(0x6D42B2F0, 0x7ECA4A90, 0x8B4E413B, 0xF423B201), "LiveRemote Wet Controller"},
    {INLINE_UID(0x6D42B2F0, 0x7ECA4A90, 0x8B4E413B, 0xF423B202), "LiveRemote Dry Controller"},
    {INLINE_UID(0x6D42B2F0, 0x7ECA4A90, 0x8B4E413B, 0xF423B203), "LiveRemote Horn Controller"},
};

bool matches(const TUID a, const TUID b) noexcept {
    return a && std::memcmp(a, b, sizeof(TUID)) == 0;
}

bool validDirection(BusDirection direction) noexcept {
    return direction == kInput || direction == kOutput;
}

// 不经浮点运算，保持每个样本的位模式。原位处理直接返回；缺少输入时清零，
// 避免宿主复用输出缓冲时把上一段音频带出。最后再写静音位，兼容共用的总线结构。
template <typename Sample>
void passThrough(int32 samples, const AudioBusBuffers* input, AudioBusBuffers& output,
                 Sample** sources, Sample** targets) noexcept {
    const auto bytes = static_cast<std::size_t>(samples) * sizeof(Sample);
    uint64 silent = 0;
    for (int32 channel = 0; channel < output.numChannels; ++channel) {
        const uint64 bit = uint64{1} << channel;
        auto* dst = targets ? targets[channel] : nullptr;
        const auto* src = input && channel < input->numChannels && sources
                              ? sources[channel] : nullptr;
        if (!src || !dst || (input->silenceFlags & bit)) {
            silent |= bit;
            if (dst)
                std::memset(dst, 0, bytes);
        } else if (src != dst) {
            std::memmove(dst, src, bytes);
        }
    }
    output.silenceFlags = silent;
}

class Processor final : public IComponent, public IAudioProcessor,
                        public IProcessContextRequirements, public IConnectionPoint {
public:
    explicit Processor(int role) : role_(role) {}

    tresult PLUGIN_API queryInterface(const TUID iid, void** obj) override {
        if (!obj)
            return kInvalidArgument;
        *obj = nullptr;
        if (matches(iid, FUnknown_iid) || matches(iid, IPluginBase_iid) || matches(iid, IComponent_iid))
            *obj = static_cast<IComponent*>(this);
        else if (matches(iid, IAudioProcessor_iid))
            *obj = static_cast<IAudioProcessor*>(this);
        else if (matches(iid, IProcessContextRequirements_iid))
            *obj = static_cast<IProcessContextRequirements*>(this);
        else if (matches(iid, IConnectionPoint_iid))
            *obj = static_cast<IConnectionPoint*>(this);
        else
            return kNoInterface;
        addRef();
        return kResultOk;
    }

    uint32 PLUGIN_API addRef() override { return ++refs_; }

    uint32 PLUGIN_API release() override {
        const auto remaining = --refs_;
        if (!remaining)
            delete this;
        return remaining;
    }

    tresult PLUGIN_API initialize(FUnknown*) override {
        if (initialized_)
            return kResultFalse;
        initialized_ = true;
        return kResultOk;
    }

    tresult PLUGIN_API terminate() override {
        initialized_ = false;
        return kResultOk;
    }

    tresult PLUGIN_API getControllerClassId(TUID cid) override {
        if (!cid)
            return kInvalidArgument;
        std::memcpy(cid, kEntries[kRoles + role_].id, sizeof(TUID));
        return kResultOk;
    }

    tresult PLUGIN_API setIoMode(IoMode) override { return kResultOk; }

    int32 PLUGIN_API getBusCount(MediaType type, BusDirection dir) override {
        return type == kAudio && validDirection(dir) ? 1 : 0;
    }

    tresult PLUGIN_API getBusInfo(MediaType type, BusDirection dir, int32 index, BusInfo& bus) override {
        if (index != 0 || !getBusCount(type, dir))
            return kInvalidArgument;
        bus = {};
        bus.mediaType = kAudio;
        bus.direction = dir;
        bus.channelCount = arrangement_ == SpeakerArr::kMono ? 1 : 2;
        bus.busType = kMain;
        bus.flags = BusInfo::kDefaultActive;
        strncpy16(bus.name, dir == kInput ? u"Input" : u"Output", 128);
        return kResultOk;
    }

    tresult PLUGIN_API getRoutingInfo(RoutingInfo& in, RoutingInfo& out) override {
        if (in.mediaType != kAudio || in.busIndex != 0)
            return kResultFalse;
        out = in;
        return kResultOk;
    }

    tresult PLUGIN_API activateBus(MediaType type, BusDirection dir, int32 index, TBool state) override {
        if (index != 0 || !getBusCount(type, dir))
            return kInvalidArgument;
        (dir == kInput ? inputActive_ : outputActive_) = state != 0;
        return kResultOk;
    }

    tresult PLUGIN_API setActive(TBool) override { return kResultOk; }

    // 角色由类 ID 决定，项目中只需保存格式版本；不保存宿主或远程连接状态。
    tresult PLUGIN_API getState(IBStream* stream) override {
        if (!stream)
            return kInvalidArgument;
        char version[] = {'L', 'R', 'P', 1};
        int32 written = 0;
        return stream->write(version, sizeof(version), &written) == kResultOk && written == sizeof(version)
                   ? kResultOk : kResultFalse;
    }

    tresult PLUGIN_API setState(IBStream* stream) override {
        if (!stream)
            return kInvalidArgument;
        char version[4]{};
        int32 read = 0;
        return stream->read(version, sizeof(version), &read) == kResultOk &&
                       read == sizeof(version) && std::memcmp(version, "LRP\x01", sizeof(version)) == 0
                   ? kResultOk : kResultFalse;
    }

    tresult PLUGIN_API setBusArrangements(SpeakerArrangement* ins, int32 numIns,
                                          SpeakerArrangement* outs, int32 numOuts) override {
        if (!ins || !outs || numIns != 1 || numOuts != 1 || ins[0] != outs[0] ||
            (ins[0] != SpeakerArr::kMono && ins[0] != SpeakerArr::kStereo))
            return kResultFalse;
        arrangement_ = ins[0];
        return kResultOk;
    }

    tresult PLUGIN_API getBusArrangement(BusDirection dir, int32 index, SpeakerArrangement& arr) override {
        if (!validDirection(dir) || index != 0)
            return kInvalidArgument;
        arr = arrangement_;
        return kResultOk;
    }

    tresult PLUGIN_API canProcessSampleSize(int32 size) override {
        return size == kSample32 || size == kSample64 ? kResultTrue : kResultFalse;
    }

    tresult PLUGIN_API setupProcessing(ProcessSetup& setup) override {
        return canProcessSampleSize(setup.symbolicSampleSize);
    }

    uint32 PLUGIN_API getLatencySamples() override { return 0; }
    uint32 PLUGIN_API getTailSamples() override { return kNoTail; }
    uint32 PLUGIN_API getProcessContextRequirements() override { return 0; }
    tresult PLUGIN_API setProcessing(TBool) override { return kResultOk; }

    tresult PLUGIN_API process(ProcessData& data) override {
        // 无自动化参数。宿主旁路和正常处理共用零延迟直通路径，允许无音频的参数刷新。
        if (data.numSamples <= 0 || !outputActive_ || data.numOutputs <= 0 || !data.outputs)
            return kResultOk;
        auto& output = data.outputs[0];
        if (!output.numChannels)
            return kResultOk;
        if (output.numChannels < 0 || output.numChannels > 2)
            return kInvalidArgument;
        const auto* input = inputActive_ && data.numInputs > 0 ? data.inputs : nullptr;
        if (data.symbolicSampleSize == kSample32)
            passThrough(data.numSamples, input, output, input ? input->channelBuffers32 : nullptr,
                        output.channelBuffers32);
        else if (data.symbolicSampleSize == kSample64)
            passThrough(data.numSamples, input, output, input ? input->channelBuffers64 : nullptr,
                        output.channelBuffers64);
        else
            return kResultFalse;
        return kResultOk;
    }

    // 分体插件的通信接口。处理器和控制器间没有私有消息，也不持有对方的指针。
    tresult PLUGIN_API connect(IConnectionPoint* peer) override { return peer ? kResultOk : kInvalidArgument; }
    tresult PLUGIN_API disconnect(IConnectionPoint* peer) override { return peer ? kResultOk : kInvalidArgument; }
    tresult PLUGIN_API notify(IMessage*) override { return kResultFalse; }

private:
    std::atomic<uint32> refs_{1};
    const int role_;
    SpeakerArrangement arrangement_ = SpeakerArr::kStereo;
    bool initialized_ = false;
    bool inputActive_ = true;
    bool outputActive_ = true;
};

class Factory final : public IPluginFactory3 {
public:
    tresult PLUGIN_API queryInterface(const TUID iid, void** obj) override {
        if (!obj)
            return kInvalidArgument;
        *obj = nullptr;
        if (!matches(iid, FUnknown_iid) && !matches(iid, IPluginFactory_iid) &&
            !matches(iid, IPluginFactory2_iid) && !matches(iid, IPluginFactory3_iid))
            return kNoInterface;
        *obj = static_cast<IPluginFactory3*>(this);
        addRef();
        return kResultOk;
    }

    // DLL 内唯一静态工厂，宿主可以释放后重新获取。
    uint32 PLUGIN_API addRef() override { return ++refs_; }
    uint32 PLUGIN_API release() override { return --refs_; }

    tresult PLUGIN_API getFactoryInfo(PFactoryInfo* info) override {
        if (!info)
            return kInvalidArgument;
        *info = PFactoryInfo(kVendor, "", "", kDefaultFactoryFlags);
        return kResultOk;
    }

    int32 PLUGIN_API countClasses() override { return kClasses; }

    tresult PLUGIN_API getClassInfo(int32 index, PClassInfo* info) override {
        if (!info || index < 0 || index >= kClasses)
            return kInvalidArgument;
        const auto& entry = kEntries[index];
        *info = PClassInfo(entry.id, PClassInfo::kManyInstances,
                           index < kRoles ? kVstAudioEffectClass : kVstComponentControllerClass, entry.name);
        return kResultOk;
    }

    tresult PLUGIN_API getClassInfo2(int32 index, PClassInfo2* info) override {
        if (!info || index < 0 || index >= kClasses)
            return kInvalidArgument;
        const auto& entry = kEntries[index];
        const bool effect = index < kRoles;
        *info = PClassInfo2(entry.id, PClassInfo::kManyInstances,
                            effect ? kVstAudioEffectClass : kVstComponentControllerClass, entry.name,
                            effect ? kSimpleModeSupported : 0, effect ? PlugType::kFxTools : "",
                            kVendor, kVersion, kVstVersionString);
        return kResultOk;
    }

    tresult PLUGIN_API getClassInfoUnicode(int32 index, PClassInfoW* info) override {
        PClassInfo2 ascii;
        if (!info || getClassInfo2(index, &ascii) != kResultOk)
            return kInvalidArgument;
        *info = PClassInfoW{};
        info->fromAscii(ascii);
        return kResultOk;
    }

    tresult PLUGIN_API setHostContext(FUnknown*) override { return kResultOk; }

    tresult PLUGIN_API createInstance(FIDString cid, FIDString iid, void** obj) override {
        if (!obj)
            return kInvalidArgument;
        *obj = nullptr;
        if (!cid || !iid)
            return kInvalidArgument;
        for (int32 i = 0; i < kClasses; ++i) {
            if (!matches(cid, kEntries[i].id))
                continue;
            FUnknown* instance;
            if (i < kRoles)
                instance = static_cast<IComponent*>(new (std::nothrow) Processor(i));
            else
                instance = createController(i - kRoles);
            if (!instance)
                return kOutOfMemory;
            const auto result = instance->queryInterface(iid, obj);
            instance->release();
            return result;
        }
        return kNoInterface;
    }

private:
    std::atomic<uint32> refs_{0};
};
} // namespace

extern "C" SMTG_EXPORT_SYMBOL Steinberg::IPluginFactory* PLUGIN_API GetPluginFactory() {
    static Factory factory;
    factory.addRef();
    return &factory;
}

extern "C" SMTG_EXPORT_SYMBOL bool InitDll() { return true; }
extern "C" SMTG_EXPORT_SYMBOL bool ExitDll() { return true; }
