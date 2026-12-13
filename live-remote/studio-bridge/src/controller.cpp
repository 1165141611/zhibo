// 仅编辑控制器在宿主 UI 线程访问 PreSonus API。音频处理器不持有任何桥接对象。
#include "pluginterfaces/vst/ivsteditcontroller.h"
#include "pluginterfaces/vst/ivstmessage.h"
#include "context.hpp"
#include <windows.h>

#include <atomic>
#include <cstdint>
#include <cstring>
#include <cwchar>
#include <new>

namespace {
using namespace Steinberg;
using namespace Steinberg::Vst;
using namespace Presonus;
namespace Keys = Presonus::ContextInfo;

struct Mailbox {
    uint32_t magic, pid, epoch, status;
    uint64_t tick;
    uint32_t present, muteMask;
    uint32_t requestId, scene, requestEpoch, ackId;
    uint64_t deadline;
    uint32_t result, reserved;
    TChar names[4][64];
};
static_assert(sizeof(Mailbox) == 576 && offsetof(Mailbox, names) == 64);
constexpr uint32_t magic = 0x3142524c;
enum Status : uint32_t {
    Ready, Missing, DuplicateRole, Unsupported, NoIdentity, OtherDocument,
    DuplicateChannel, Unreadable, WrongThread
};
enum Result : uint32_t { Confirmed, Expired, Changed, WriteFailed, Mismatch, Invalid };

struct Identity {
    TChar document[128]{};
    TChar channel[4][128]{};
};

class Controller;
void attach(Controller*);
void detach(Controller*);
std::atomic<bool> dirty{true};

class Controller final : public IEditController, public IContextInfoHandler,
                         public IContextInfoHandler2, public IConnectionPoint {
    std::atomic<uint32> refs_{1};
    IComponentHandler* handler_ = nullptr;

public:
    const int role;
    Controller* next = nullptr;
    IContextInfoProvider2* provider = nullptr;

    explicit Controller(int index) : role(index) {}
    ~Controller() { setComponentHandler(nullptr); }

    tresult PLUGIN_API queryInterface(const TUID iid, void** out) override {
        if (!iid || !out) return kInvalidArgument;
        *out = nullptr;
        auto match = [&](const TUID other) { return std::memcmp(iid, other, sizeof(TUID)) == 0; };
        if (match(FUnknown_iid) || match(IPluginBase_iid) || match(IEditController_iid))
            *out = static_cast<IEditController*>(this);
        else if (match(IContextInfoHandler2_iid)) *out = static_cast<IContextInfoHandler2*>(this);
        else if (match(IContextInfoHandler_iid)) *out = static_cast<IContextInfoHandler*>(this);
        else if (match(IConnectionPoint_iid)) *out = static_cast<IConnectionPoint*>(this);
        else return kNoInterface;
        addRef();
        return kResultOk;
    }

    uint32 PLUGIN_API addRef() override { return ++refs_; }
    uint32 PLUGIN_API release() override {
        auto n = --refs_;
        if (!n) delete this;
        return n;
    }
    tresult PLUGIN_API initialize(FUnknown*) override { return kResultOk; }
    tresult PLUGIN_API terminate() override { return setComponentHandler(nullptr); }
    tresult PLUGIN_API setComponentHandler(IComponentHandler* handler) override {
        if (handler == handler_) return kResultOk;
        if (handler_) {
            detach(this);
            if (provider) provider->release();
            provider = nullptr;
            handler_->release();
        }
        handler_ = handler;
        if (handler_) {
            handler_->addRef();
            void* raw = nullptr;
            if (handler_->queryInterface(IContextInfoProvider2_iid, &raw) == kResultOk)
                provider = static_cast<IContextInfoProvider2*>(raw);
            attach(this);
        }
        return kResultOk;
    }

    // 回调可能由一次写静音同步触发。留到下一帧读取，不在回调里重入宿主。
    void PLUGIN_API notifyContextInfoChange() override { dirty.store(true); }
    void PLUGIN_API notifyContextInfoChange(FIDString) override { dirty.store(true); }
    tresult PLUGIN_API connect(IConnectionPoint*) override { return kResultOk; }
    tresult PLUGIN_API disconnect(IConnectionPoint*) override { return kResultOk; }
    tresult PLUGIN_API notify(IMessage*) override { return kResultFalse; }

    tresult PLUGIN_API setComponentState(IBStream*) override { return kResultOk; }
    tresult PLUGIN_API setState(IBStream*) override { return kResultOk; }
    tresult PLUGIN_API getState(IBStream*) override { return kResultOk; }
    int32 PLUGIN_API getParameterCount() override { return 0; }
    tresult PLUGIN_API getParameterInfo(int32, ParameterInfo&) override { return kResultFalse; }
    tresult PLUGIN_API getParamStringByValue(ParamID, ParamValue, String128) override { return kResultFalse; }
    tresult PLUGIN_API getParamValueByString(ParamID, TChar*, ParamValue&) override { return kResultFalse; }
    ParamValue PLUGIN_API normalizedParamToPlain(ParamID, ParamValue v) override { return v; }
    ParamValue PLUGIN_API plainParamToNormalized(ParamID, ParamValue v) override { return v; }
    ParamValue PLUGIN_API getParamNormalized(ParamID) override { return 0.; }
    tresult PLUGIN_API setParamNormalized(ParamID, ParamValue) override { return kResultFalse; }
    IPlugView* PLUGIN_API createView(FIDString) override { return nullptr; }
};

template<size_t N>
bool readId(IContextInfoProvider2* p, FIDString key, TChar (&value)[N]) {
    return p->getContextInfoString(value, N, key) == kResultOk && value[0] && !value[N-1];
}

struct Bank {
    IContextInfoProvider2* channels[4]{};
    Identity identity{};

    Status capture(Mailbox& view, Controller* first) {
        view.present = 0;
        view.muteMask = 0;
        std::memset(view.names, 0, sizeof(view.names));
        for (Controller* c = first; c; c = c->next) {
            const int i = c->role;
            if (view.present & (1u << i)) return DuplicateRole;
            view.present |= 1u << i;
            if (!c->provider) return Unsupported;
            channels[i] = c->provider;
        }
        for (int i = 0; i < 4; ++i) {
            auto* p = channels[i];
            if (!p) continue;
            p->getContextInfoString(view.names[i], 64, Keys::kName);
            view.names[i][63] = 0;
            TChar doc[128]{}, active[128]{};
            int32 main = -1;
            if (!readId(p, Keys::kID, identity.channel[i]) ||
                !readId(p, Keys::kDocumentID, doc) ||
                !readId(p, Keys::kActiveDocumentID, active) ||
                p->getContextInfoValue(main, Keys::kMain) != kResultOk || main != 0)
                return NoIdentity;
            if (!identity.document[0]) std::memcpy(identity.document, doc, sizeof(doc));
            if (std::memcmp(identity.document, doc, sizeof(doc)) || std::memcmp(doc, active, sizeof(doc)))
                return OtherDocument;
            for (int j = 0; j < i; ++j) {
                if (!std::memcmp(identity.channel[j], identity.channel[i], sizeof(identity.channel[i])))
                    return DuplicateChannel;
            }
            int32 muted = -1;
            if (p->getContextInfoValue(muted, Keys::kMute) != kResultOk || (muted != 0 && muted != 1))
                return Unreadable;
            if (muted) view.muteMask |= 1u << i;
        }
        return view.present == 15 ? Ready : Missing;
    }
};

// 仅共享固定大小的状态与一个可覆盖请求。互斥体不跨宿主调用，UI 线程从不等待客户端。
struct Transport {
    HANDLE mutex = nullptr;
    HANDLE mapping = nullptr;
    Mailbox* data = nullptr;

    bool open() {
        wchar_t name[128] = L"Local\\LiveRemote.S1Bridge.v1";
        wchar_t value[2]{};
        if (GetEnvironmentVariableW(L"LIVEREMOTE_BRIDGE_TEST", value, 2) == 1 && value[0] == L'1')
            std::swprintf(name, 128, L"Local\\LiveRemote.S1Bridge.Test.%lu", GetCurrentProcessId());
        wchar_t lockName[144]{};
        std::swprintf(lockName, 144, L"%ls.Lock", name);
        mutex = CreateMutexW(nullptr, FALSE, lockName);
        if (!mutex) return false;
        mapping = CreateFileMappingW(INVALID_HANDLE_VALUE, nullptr, PAGE_READWRITE, 0, sizeof(Mailbox), name);
        // 另一个宿主已有映射时不抢占，也不重新执行残留指令。
        if (!mapping || GetLastError() == ERROR_ALREADY_EXISTS) return false;
        data = static_cast<Mailbox*>(MapViewOfFile(mapping, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(Mailbox)));
        return data != nullptr;
    }
    void close() {
        if (data) UnmapViewOfFile(data);
        if (mapping) CloseHandle(mapping);
        if (mutex) CloseHandle(mutex);
        data = nullptr;
        mapping = mutex = nullptr;
    }
    bool lock() const {
        DWORD r = WaitForSingleObject(mutex, 0);
        if (r == WAIT_OBJECT_0) return true;
        if (r == WAIT_ABANDONED) {
            data->ackId = data->requestId;
            data->result = Changed;
            ReleaseMutex(mutex);
        }
        return false;
    }
    void unlock() const { ReleaseMutex(mutex); }
};

// 同一宿主进程内四个控制器共用一只消息窗口。最后一个实例卸载即释放窗口与共享内存。
constexpr wchar_t windowClass[] = L"LiveRemote.S1Bridge.Clock.v1";
struct Session {
    Transport ipc;
    HWND window = nullptr;
    HINSTANCE module = nullptr;
    Controller* first = nullptr;
    Identity previous{};
    uint32_t epoch = 0;
    uint32_t lastStatus = Missing;
    uint32_t handled = 0, outcome = 0;
    bool inTick = false;
    uint64_t lastRead = 0;
    uint64_t retryAt = 0;
    std::atomic<DWORD> owner{};
    std::atomic<int> foreign{};

    bool start();
    void stop();
    void update();
    void capture(Mailbox& view, Bank& bank) {
        view.status = foreign.load() ? WrongThread : bank.capture(view, first);
        if (view.status != lastStatus || std::memcmp(&previous, &bank.identity, sizeof(previous))) {
            ++epoch;
            lastStatus = view.status;
            previous = bank.identity;
        }
        view.epoch = epoch;
        lastRead = GetTickCount64();
    }

    Result apply(Mailbox& view, Bank& bank) {
        if (view.scene < 1 || view.scene > 5) return Invalid;
        if (view.status != Ready || view.epoch != view.requestEpoch) return Changed;
        if (view.deadline <= GetTickCount64()) return Expired;
        const unsigned target = view.scene == 5 ? 15 : 15 ^ (1u << (view.scene - 1));
        if (target == view.muteMask) return Confirmed;

        // 先关旧轨，实读确认所有非目标轨已静音后再开目标。写入出错时绝不盲目开麦。
        bool failed = false;
        for (int i = 0; i < 4; ++i) {
            if ((target & ~view.muteMask) & (1u << i)) {
                if (bank.channels[i]->setContextInfoValue(Keys::kMute, int32(1)) != kResultOk)
                    failed = true;
            }
        }
        bank = {};
        capture(view, bank);
        if (view.status != Ready || view.epoch != view.requestEpoch) return Changed;
        if (failed) return WriteFailed;
        if ((view.muteMask & target) != target) return Mismatch;
        if (view.muteMask != target) {
            if (!ipc.lock()) return Changed;
            bool current = ipc.data->requestId == view.requestId;
            ipc.unlock();
            if (!current) return Changed;
            if (view.deadline <= GetTickCount64()) return Expired;
            auto* p = bank.channels[view.scene - 1];
            failed = p->setContextInfoValue(Keys::kMute, int32(0)) != kResultOk;
            bank = {};
            capture(view, bank);
            if (view.status != Ready || view.epoch != view.requestEpoch) return Changed;
            if (failed) return WriteFailed;
        }
        return view.muteMask == target ? Confirmed : Mismatch;
    }
};
Session session;

void Session::update() {
    if (inTick || !first) return;
    if (!ipc.data) {
        // 读者可能在乐曲切换时短暂保留旧映射。等名字空闲后创建全新的会话，
        // 不接管仍在运行的宿主，也不把上一次的请求带进新乐曲。
        const auto now = GetTickCount64();
        if (now < retryAt) return;
        if (!ipc.open()) {
            ipc.close();
            retryAt = now + 500;
            return;
        }
        dirty.store(true);
    }
    if (!ipc.lock()) return;
    Mailbox view = *ipc.data;
    ipc.unlock();
    bool command = view.requestId != view.ackId;
    bool refresh = dirty.exchange(false);
    if (!command && !refresh && GetTickCount64() - lastRead < 150) return;
    inTick = true;
    Bank bank;
    capture(view, bank);
    if (command) {
        // 写回时互斥体可能正在被客户端占用。下个 tick 只重试发布，不重放已执行的切换。
        if (handled != view.requestId) {
            outcome = apply(view, bank);
            handled = view.requestId;
        }
        view.result = outcome;
        view.ackId = handled;
    }
    view.magic = magic;
    view.pid = GetCurrentProcessId();
    view.tick = GetTickCount64();
    if (ipc.data && ipc.lock()) {
        // 读宿主期间可能收到新的闭麦请求。发布回读时保留客户端最新写入的请求。
        const auto& current = *ipc.data;
        view.requestId = current.requestId;
        view.scene = current.scene;
        view.requestEpoch = current.requestEpoch;
        view.deadline = current.deadline;
        *ipc.data = view;
        ipc.unlock();
    } else {
        dirty.store(true);
    }
    inTick = false;
}

LRESULT CALLBACK clockProc(HWND hwnd, UINT message, WPARAM w, LPARAM l) {
    if (message == WM_TIMER && w == 1) {
        session.update();
        return 0;
    }
    return DefWindowProcW(hwnd, message, w, l);
}

bool Session::start() {
    handled = outcome = 0;
    retryAt = 0;
    if (!GetModuleHandleExW(GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
                            reinterpret_cast<LPCWSTR>(&clockProc), &module)) return false;
    WNDCLASSW cls{};
    cls.lpfnWndProc = clockProc;
    cls.hInstance = module;
    cls.lpszClassName = windowClass;
    if (!RegisterClassW(&cls)) return false;
    window = CreateWindowExW(0, windowClass, L"", 0, 0, 0, 0, 0, HWND_MESSAGE, nullptr, module, nullptr);
    return window && SetTimer(window, 1, 15, nullptr) != 0;
}

void Session::stop() {
    if (window) {
        KillTimer(window, 1);
        DestroyWindow(window);
        window = nullptr;
    }
    if (module) UnregisterClassW(windowClass, module);
    module = nullptr;
    // 最后一个实例卸载后，即使有读者尚未释放此映射，也不再报告可切换。
    if (ipc.data && ipc.lock()) {
        ipc.data->status = Missing;
        ipc.data->present = 0;
        ipc.data->ackId = ipc.data->requestId;
        ipc.data->result = Changed;
        ipc.unlock();
    }
    ipc.close();
}

void attach(Controller* c) {
    DWORD tid = GetCurrentThreadId(), empty = 0;
    if (!session.owner.compare_exchange_strong(empty, tid) && empty != tid) {
        ++session.foreign;
    } else {
        if (!session.first && !session.start()) session.stop();
        c->next = session.first;
        session.first = c;
        ++session.epoch;
    }
    dirty.store(true);
}

void detach(Controller* c) {
    if (session.owner.load() != GetCurrentThreadId()) {
        --session.foreign;
    } else {
        auto** node = &session.first;
        while (*node && *node != c) node = &(*node)->next;
        if (*node) *node = c->next;
        c->next = nullptr;
        ++session.epoch;
        if (!session.first) {
            session.stop();
            session.owner.store(0);
        }
    }
    dirty.store(true);
}
} // namespace

Steinberg::Vst::IEditController* createController(int role) {
    return new (std::nothrow) Controller(role);
}
