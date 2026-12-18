#pragma once
// Access to REAPER's native extension API from a JUCE VST3, via IReaperHostApplication.
//
// THREADING RULE (project-wide): every function obtained here may only be called from the
// message/GUI thread. Never from processBlock. Use assertMessageThread() at call sites.

#include <cstdint>
#include <string>

namespace Steinberg { class FUnknown; }

namespace tk
{
class ReaperHost
{
public:
    // Called from VST3ClientExtensions::setIHostApplication. Safe to call with nullptr.
    void attach (Steinberg::FUnknown* hostApplication);

    bool isReaper() const noexcept { return hostApp != nullptr; }

    // Returns nullptr if not running in REAPER or function missing.
    void* getApi (const char* name) const;

    template <typename Fn>
    Fn get (const char* name) const { return reinterpret_cast<Fn> (getApi (name)); }

    // w: 1=track, 2=take, 3=project, 4=fxdsp, 5=trackchan
    void* getParent (uint32_t w) const;

    static bool onMessageThread();

private:
    void* hostApp = nullptr; // IReaperHostApplication*
};
} // namespace tk
