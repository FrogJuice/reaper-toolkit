# MASTER v1: profile-matching mastering VST3 + offline render/test tool sharing the same engine.

juce_add_plugin(TkMaster
  COMPANY_NAME "ReaperToolkit"
  PLUGIN_MANUFACTURER_CODE Rtkt
  PLUGIN_CODE TkMs
  PRODUCT_NAME "TK Master"
  FORMATS VST3
  IS_SYNTH FALSE
  NEEDS_MIDI_INPUT FALSE
  VST3_CATEGORIES Fx Mastering
  COPY_PLUGIN_AFTER_BUILD FALSE)
target_sources(TkMaster PRIVATE MasterProcessor.cpp MasterEditor.cpp MasterCore.cpp)
target_include_directories(TkMaster PRIVATE ${CMAKE_CURRENT_SOURCE_DIR})
target_compile_definitions(TkMaster PUBLIC
  JUCE_WEB_BROWSER=0 JUCE_USE_CURL=0 JUCE_VST3_CAN_REPLACE_VST2=0 JUCE_DISPLAY_SPLASH_SCREEN=0)
target_link_libraries(TkMaster PRIVATE
  tk_analysis tk_common juce::juce_audio_utils juce::juce_dsp
  juce::juce_recommended_config_flags juce::juce_recommended_warning_flags)
tk_install_vst3(TkMaster)

juce_add_console_app(tk_master_render PRODUCT_NAME "tk_master_render")
target_sources(tk_master_render PRIVATE tk_master_render.cpp MasterCore.cpp)
target_include_directories(tk_master_render PRIVATE ${CMAKE_CURRENT_SOURCE_DIR})
target_compile_definitions(tk_master_render PRIVATE
  JUCE_WEB_BROWSER=0 JUCE_USE_CURL=0 JUCE_DISPLAY_SPLASH_SCREEN=0)
target_link_libraries(tk_master_render PRIVATE
  tk_analysis juce::juce_audio_formats juce::juce_dsp juce::juce_events
  juce::juce_recommended_config_flags)
