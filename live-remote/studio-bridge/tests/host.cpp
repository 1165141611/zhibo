// 仅用于测试。加载发行版 DLL，在本进程模拟四个独立的 Studio One 混音通道。
#ifndef WIN32_LEAN_AND_MEAN
#define WIN32_LEAN_AND_MEAN
#endif
#ifndef NOMINMAX
#define NOMINMAX
#endif
#include <windows.h>
#include <shellapi.h>
#include "pluginterfaces/vst/ivstaudioprocessor.h"
#include "pluginterfaces/vst/ivsteditcontroller.h"
#include "pluginterfaces/vst/ivsthostapplication.h"
#include "context.hpp"

#include <array>
#include <atomic>
#include <cstdlib>
#include <cstring>
#include <iostream>
#include <memory>
#include <sstream>
#include <string>
#include <thread>
#include <type_traits>

using namespace Steinberg;
using namespace Steinberg::Vst;
namespace ctx = Presonus::ContextInfo;

namespace {
void check(bool ok, const char* what, int line) {
    if (!ok) {
        std::cerr << "test-host:" << line << ": " << what << std::endl;
        std::exit(1);
    }
}
#define CHECK(expr) check((expr), #expr, __LINE__)

const DWORD uiThread = GetCurrentThreadId();
constexpr const char16_t* names[] = {u"聊天", u"湿唱", u"干唱", u"喇叭"};
constexpr const char16_t* ids[] = {u"track-A", u"track-B", u"track-C", u"track-D", u"extra"};
constexpr const char* classes[] = {"LiveRemote Chat", "LiveRemote Wet", "LiveRemote Dry", "LiveRemote Horn"};

bool equal(const TUID a, const TUID b) { return std::memcmp(a, b, sizeof(TUID)) == 0; }
bool attr(FIDString id, FIDString expected) { return id && std::strcmp(id, expected) == 0; }

template<typename T>
T* query(FUnknown* object, const TUID iid) {
    void* out = nullptr;
    CHECK(object->queryInterface(iid, &out) == kResultOk && out);
    return static_cast<T*>(out);
}

template<typename T>
T* create(IPluginFactory* factory, const TUID cid, const TUID iid) {
    void* out = nullptr;
    CHECK(factory->createInstance(cid, iid, &out) == kResultOk && out);
    return static_cast<T*>(out);
}

// 内存内处理，不打开音频设备。覆盖单、双声道，原位、独立缓冲、缺少输入和静音标志。
template<typename Sample>
void testAudio(IComponent* component, IAudioProcessor* processor, int channels) {
    constexpr int32 format = std::is_same_v<Sample, float> ? kSample32 : kSample64;
    SpeakerArrangement layout = channels == 1 ? SpeakerArr::kMono : SpeakerArr::kStereo;
    CHECK(processor->setBusArrangements(&layout, 1, &layout, 1) == kResultTrue);
    ProcessSetup setup{kRealtime, format, 64, 48000.0};
    CHECK(processor->setupProcessing(setup) == kResultOk);
    for (auto dir : {kInput, kOutput}) {
        BusInfo info{};
        CHECK(component->getBusInfo(kAudio, dir, 0, info) == kResultOk && info.channelCount == channels);
        CHECK(component->activateBus(kAudio, dir, 0, true) == kResultOk);
    }
    CHECK(component->setActive(true) == kResultOk);
    CHECK(processor->setProcessing(true) == kResultOk);
    ProcessData block;
    block.symbolicSampleSize = format;
    CHECK(processor->process(block) == kResultOk);
    Sample data[2][4]{{-0.125, 0, 0.375, 0.5}, {-0.75, 0.25, -0.5, 0.625}};
    Sample out[2][4]{}, zero[4]{};
    Sample* source[]{data[0], data[1]};
    Sample* target[]{out[0], out[1]};
    AudioBusBuffers input, output;
    input.numChannels = output.numChannels = channels;
    if constexpr (format == kSample32) {
        input.channelBuffers32 = source;
        output.channelBuffers32 = target;
    } else {
        input.channelBuffers64 = source;
        output.channelBuffers64 = target;
    }
    block.numSamples = 4;
    block.numInputs = block.numOutputs = 1;
    block.inputs = block.outputs = &input;
    CHECK(processor->process(block) == kResultOk && data[0][0] == -0.125);
    block.outputs = &output;
    output.silenceFlags = 3;
    CHECK(processor->process(block) == kResultOk && output.silenceFlags == 0);
    CHECK(std::memcmp(data, out, sizeof(data[0]) * channels) == 0);
    input.silenceFlags = 1;
    CHECK(processor->process(block) == kResultOk && output.silenceFlags == 1);
    CHECK(std::memcmp(out[0], zero, sizeof(zero)) == 0);
    if (channels == 2)
        CHECK(std::memcmp(out[1], data[1], sizeof(zero)) == 0);
    input.silenceFlags = 0;
    block.numInputs = 0;
    block.inputs = nullptr;
    out[0][0] = 1;
    CHECK(processor->process(block) == kResultOk && output.silenceFlags == (1u << channels) - 1);
    for (int i = 0; i < channels; ++i)
        CHECK(std::memcmp(out[i], zero, sizeof(zero)) == 0);
    CHECK(processor->setProcessing(false) == kResultOk);
    CHECK(component->setActive(false) == kResultOk);
}

struct Channel final : IHostApplication, IComponentHandler, Presonus::IContextInfoProvider3 {
    std::atomic<uint32> refs{1};
    IComponent* processor{};
    IEditController* controller{};
    Presonus::IContextInfoHandler2* listener{};
    int role{}, identity{}, writes{};
    bool muted{}, mainOutput{}, otherDocument{}, inactive{}, reject{}, unreadable{};

    tresult PLUGIN_API queryInterface(const TUID iid, void** out) override {
        CHECK(out != nullptr);
        *out = nullptr;
        if (equal(iid, FUnknown_iid) || equal(iid, IHostApplication_iid))
            *out = static_cast<IHostApplication*>(this);
        else if (equal(iid, IComponentHandler_iid))
            *out = static_cast<IComponentHandler*>(this);
        else if (equal(iid, Presonus::IContextInfoProvider_iid) ||
                 equal(iid, Presonus::IContextInfoProvider2_iid) ||
                 equal(iid, Presonus::IContextInfoProvider3_iid))
            *out = static_cast<Presonus::IContextInfoProvider3*>(this);
        else
            return kNoInterface;
        addRef();
        return kResultOk;
    }

    uint32 PLUGIN_API addRef() override { return ++refs; }
    uint32 PLUGIN_API release() override { return --refs; }
    tresult PLUGIN_API getName(String128 name) override {
        strncpy16(name, u"Studio One", 128);
        return kResultOk;
    }
    tresult PLUGIN_API createInstance(TUID, TUID, void** obj) override {
        *obj = nullptr;
        return kNoInterface;
    }
    tresult PLUGIN_API beginEdit(ParamID) override { return kNotImplemented; }
    tresult PLUGIN_API performEdit(ParamID, ParamValue) override { return kNotImplemented; }
    tresult PLUGIN_API endEdit(ParamID) override { return kNotImplemented; }
    tresult PLUGIN_API restartComponent(int32) override { return kNotImplemented; }

    tresult PLUGIN_API getContextInfoString(TChar* out, int32 size, FIDString id) override {
        CHECK(GetCurrentThreadId() == uiThread && size > 0);
        const TChar* text = nullptr;
        if (attr(id, ctx::kID)) text = ids[identity];
        if (attr(id, ctx::kName)) text = names[role];
        if (attr(id, ctx::kDocumentID)) text = otherDocument ? u"other" : u"doc-1";
        if (attr(id, ctx::kActiveDocumentID)) text = inactive ? u"inactive" : u"doc-1";
        if (!text) return kResultFalse;
        strncpy16(out, text, size);
        out[size - 1] = 0;
        return kResultOk;
    }
    tresult PLUGIN_API getContextInfoValue(int32& value, FIDString id) override {
        CHECK(GetCurrentThreadId() == uiThread);
        if (attr(id, ctx::kMute) && !unreadable) value = muted;
        else if (attr(id, ctx::kMain)) value = mainOutput;
        else if (attr(id, ctx::kType)) value = ctx::kTrack;
        else if (attr(id, ctx::kIndex)) value = identity;
        else return kResultFalse;
        return kResultOk;
    }
    tresult PLUGIN_API getContextInfoValue(double&, FIDString) override { return kResultFalse; }
    tresult PLUGIN_API setContextInfoValue(FIDString id, int32 value) override {
        CHECK(GetCurrentThreadId() == uiThread && attr(id, ctx::kMute) && (value == 0 || value == 1));
        ++writes;
        if (reject) return kResultFalse;
        muted = value != 0;
        notify(ctx::kMute);
        return kResultOk;
    }
    // 若调用错误的 ABI 槽，即使错误值碰巧是 0，也必须判失败。
    tresult PLUGIN_API setContextInfoValue(FIDString, double) override {
        CHECK(false);
        return kResultFalse;
    }
    tresult PLUGIN_API setContextInfoString(FIDString, TChar*) override { return kResultFalse; }
    tresult PLUGIN_API beginEditContextInfoValue(FIDString) override { return kResultOk; }
    tresult PLUGIN_API endEditContextInfoValue(FIDString) override { return kResultOk; }

    void notify(FIDString id = "") {
        if (listener)
            listener->notifyContextInfoChange(id);
    }

    void mount(IPluginFactory* factory, int number, int track) {
        CHECK(!processor && !controller);
        role = number;
        identity = track;
        PClassInfo effect{}, edit{};
        CHECK(factory->getClassInfo(role, &effect) == kResultOk);
        CHECK(std::strcmp(effect.name, classes[role]) == 0);
        CHECK(std::strcmp(effect.category, kVstAudioEffectClass) == 0);
        auto* app = static_cast<IHostApplication*>(this);
        processor = create<IComponent>(factory, effect.cid, IComponent_iid);
        TUID cid{};
        CHECK(processor->getControllerClassId(cid) == kResultOk);
        CHECK(factory->getClassInfo(role + 4, &edit) == kResultOk);
        CHECK(equal(edit.cid, cid) && std::strcmp(edit.category, kVstComponentControllerClass) == 0);
        CHECK(processor->initialize(app) == kResultOk);
        auto* audio = query<IAudioProcessor>(processor, IAudioProcessor_iid);
        CHECK(audio->getLatencySamples() == 0 && audio->getTailSamples() == kNoTail);
        for (int n : {1, 2}) {
            testAudio<float>(processor, audio, n);
            testAudio<double>(processor, audio, n);
        }
        audio->release();
        controller = create<IEditController>(factory, cid, IEditController_iid);
        CHECK(controller->initialize(app) == kResultOk);
        listener = query<Presonus::IContextInfoHandler2>(controller, Presonus::IContextInfoHandler2_iid);
        CHECK(controller->setComponentHandler(this) == kResultOk);
        notify();
    }

    void unmount() {
        if (!controller) return;
        listener->release();
        listener = nullptr;
        controller->setComponentHandler(nullptr);
        CHECK(controller->terminate() == kResultOk);
        controller->release();
        controller = nullptr;
        CHECK(processor->terminate() == kResultOk);
        processor->release();
        processor = nullptr;
        CHECK(refs == 1);
    }
};

// 标准输入由独立线程读取，所有宿主调用回到同一个 Win32 消息循环。
void run(IPluginFactory* factory) {
    Channel channels[5];
    for (int i = 0; i < 4; ++i)
        channels[i].mount(factory, i, i);

    constexpr UINT command = WM_APP + 101;
    MSG msg{};
    PeekMessageW(&msg, nullptr, 0, 0, PM_NOREMOVE);
    std::thread input([] {
        std::string line;
        while (std::getline(std::cin, line) && line != "quit") {
            auto* text = new std::string(line);
            CHECK(PostThreadMessageW(uiThread, command, 0, reinterpret_cast<LPARAM>(text)) != 0);
        }
        PostThreadMessageW(uiThread, WM_QUIT, 0, 0);
    });
    std::cout << "READY" << std::endl;
    while (GetMessageW(&msg, nullptr, 0, 0) > 0) {
        if (msg.hwnd || msg.message != command) {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
            continue;
        }
        std::unique_ptr<std::string> text(reinterpret_cast<std::string*>(msg.lParam));
        std::istringstream in(*text);
        std::string op;
        int role = 0, value = 0;
        in >> op >> role >> value;
        CHECK(role >= 0 && role < 4);
        auto& target = channels[role];
        if (op == "extra") {
            if (value) channels[4].mount(factory, role, 4);
            else channels[4].unmount();
        } else if (op == "mount") {
            if (value) target.mount(factory, role, role);
            else target.unmount();
        } else if (op != "status") {
            CHECK(target.controller);
            if (op == "mute") target.muted = value != 0;
            else if (op == "identity") {
                CHECK(value >= 0 && value < 4);
                target.identity = value;
            } else if (op == "document") target.otherDocument = value != 0;
            else if (op == "inactive") target.inactive = value != 0;
            else if (op == "main") target.mainOutput = value != 0;
            else if (op == "reject") target.reject = value != 0;
            else if (op == "unreadable") target.unreadable = value != 0;
            else CHECK(false);
            target.notify(op == "mute" ? ctx::kMute : "");
        }
        int mask = 0, writes = 0;
        for (int i = 0; i < 5; ++i) {
            if (channels[i].muted)
                mask |= 1 << i;
            writes += channels[i].writes;
        }
        std::cout << "OK " << mask << " " << writes << std::endl;
    }
    input.join();
    for (auto& channel : channels)
        channel.unmount();
}
} // namespace

int main() {
    static_assert(sizeof(void*) == 8, "x64 host required");
    wchar_t test[2]{};
    CHECK(GetEnvironmentVariableW(L"LIVEREMOTE_BRIDGE_TEST", test, 2) == 1 && test[0] == L'1');
    int argc = 0;
    auto** argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    CHECK(argv && argc == 2);
    HMODULE module = LoadLibraryW(argv[1]);
    LocalFree(argv);
    CHECK(module);
    using Entry = bool (*)();
    auto init = reinterpret_cast<Entry>(GetProcAddress(module, "InitDll"));
    auto exitDll = reinterpret_cast<Entry>(GetProcAddress(module, "ExitDll"));
    auto getFactory = reinterpret_cast<GetFactoryProc>(GetProcAddress(module, "GetPluginFactory"));
    CHECK(init && exitDll && getFactory && init());
    auto* factory = getFactory();
    CHECK(factory && factory->countClasses() == 8);
    PFactoryInfo info;
    CHECK(factory->getFactoryInfo(&info) == kResultOk && std::strcmp(info.vendor, "LiveRemote") == 0);
    auto* extended = query<IPluginFactory3>(factory, IPluginFactory3_iid);
    std::array<PClassInfo2, 8> entries{};
    for (int32 i = 0; i < 8; ++i) {
        PClassInfoW wide;
        CHECK(extended->getClassInfo2(i, &entries[i]) == kResultOk);
        CHECK(extended->getClassInfoUnicode(i, &wide) == kResultOk && equal(entries[i].cid, wide.cid));
        for (int32 j = 0; j < i; ++j)
            CHECK(!equal(entries[i].cid, entries[j].cid));
    }
    extended->release();
    run(factory);
    factory->release();
    CHECK(exitDll());
    CHECK(FreeLibrary(module) != 0);
    std::cout << "PASS shutdown" << std::endl;
}
