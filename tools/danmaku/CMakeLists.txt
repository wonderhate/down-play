cmake_minimum_required(VERSION 3.20)
project(downplay_danmaku LANGUAGES C CXX)

add_library(downplay-danmaku SHARED blend.c surface.cpp)
target_link_libraries(downplay-danmaku PRIVATE d2d1 d3d11 dcomp)
set_target_properties(downplay-danmaku PROPERTIES
    C_STANDARD 11
    C_STANDARD_REQUIRED YES
    CXX_STANDARD 17
    CXX_STANDARD_REQUIRED YES
    MSVC_RUNTIME_LIBRARY "MultiThreaded$<$<CONFIG:Debug>:Debug>"
)
