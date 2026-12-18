#include "tk_reaper_host.h"

#include <juce_events/juce_events.h>
#include <cstring>

JUCE_BEGIN_IGNORE_WARNINGS_MSVC (4100)
#include <pluginterfaces/base/ftypes.h>
#include <pluginterfaces/base/funknown.h>
JUCE_END_IGNORE_WARNINGS_MSVC

namespace tk::reaper_sdk
{
using namespace Steinberg;
#include "reaper_vst3_interfaces.h"
DEF_CLASS_IID (IReaperHostApplication)
} // namespace tk::reaper_sdk

namespace tk
{
void ReaperHost::attach (Steinberg::FUnknown* ptr)
{
    if (ptr == nullptr || hostApp != nullptr)
        return;

    void* obj = nullptr;
    if (ptr->queryInterface (reaper_sdk::IReaperHostApplication::iid, &obj) == Steinberg::kResultOk && obj != nullptr)
        hostApp = obj; // REAPER owns it; lifetime matches the plugin instance
}

void* ReaperHost::getApi (const char* name) const
{
    if (hostApp == nullptr)
        return nullptr;
    return static_cast<reaper_sdk::IReaperHostApplication*> (hostApp)->getReaperApi (name);
}

void* ReaperHost::getParent (uint32_t w) const
{
    if (hostApp == nullptr)
        return nullptr;
    return static_cast<reaper_sdk::IReaperHostApplication*> (hostApp)->getReaperParent (w);
}

bool ReaperHost::onMessageThread()
{
    auto* mm = juce::MessageManager::getInstanceWithoutCreating();
    return mm != nullptr && mm->isThisTheMessageThread();
}
} // namespace tk
