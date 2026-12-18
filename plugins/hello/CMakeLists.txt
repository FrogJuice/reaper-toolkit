juce_add_plugin(TkHello
  COMPANY_NAME "ReaperToolkit"
  PLUGIN_MANUFACTURER_CODE Rtkt
  PLUGIN_CODE TkHl
  PRODUCT_NAME "TK Hello"
  FORMATS VST3
  IS_SYNTH FALSE
  NEEDS_MIDI_INPUT FALSE
  COPY_PLUGIN_AFTER_BUILD FALSE)

target_sources(TkHello PRIVATE HelloProcessor.cpp)
target_compile_definitions(TkHello PUBLIC
  JUCE_WEB_BROWSER=0 JUCE_USE_CURL=0 JUCE_VST3_CAN_REPLACE_VST2=0
  JUCE_DISPLAY_SPLASH_SCREEN=0)
target_link_libraries(TkHello PRIVATE
  tk_common
  juce::juce_audio_utils
  juce::juce_recommended_config_flags juce::juce_recommended_warning_flags)

tk_install_vst3(TkHello)
