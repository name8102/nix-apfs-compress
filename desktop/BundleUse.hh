#pragma once
#include <libproc.h>
#include <mach/vm_prot.h>
#include <string_view>

// lsof reports both code and mapped data as "txt". Match the backing vnode
// rather than the path or process name. Only inspect region metadata, never
// memory. An ambiguous or incomplete walk is not evidence of a passive read.
inline bool passiveMapping(pid_t pid, const struct stat &file)
{
    uint64_t pos = 0;
    bool found = false;
    for (size_t i = 0; i < 65536; ++i) {
        proc_regionwithpathinfo region{};
        errno = 0;
        int n = ::proc_pidinfo(pid, PROC_PIDREGIONPATHINFO, pos, &region, sizeof(region));
        if (n != sizeof(region)) return n == 0 && errno == EINVAL && found;
        auto &v = region.prp_vip.vip_vi.vi_stat;
        auto &p = region.prp_prinfo;
        auto next = p.pri_address + p.pri_size;
        if (next <= pos) return false;
        pos = next;
        if (file.st_ino != v.vst_ino || static_cast<uint32_t>(file.st_dev) != v.vst_dev) continue;
        if (p.pri_protection != VM_PROT_READ) return false;
        if ((p.pri_max_protection & VM_PROT_WRITE)
            && ((p.pri_flags & PROC_REGION_SHARED) || (p.pri_share_mode != SM_COW && p.pri_share_mode != SM_PRIVATE)))
            return false;
        found = true;
    }
    return false;
}

inline bool passiveUse(pid_t pid, std::string_view app, const struct stat &file, bool mapped, bool readOnly)
{
    if (pid <= 0 || (!mapped && !readOnly) || !S_ISREG(file.st_mode) || file.st_mode & 0111) return false;
    char path[PROC_PIDPATHINFO_MAXSIZE]{};
    if (::proc_pidpath(pid, path, sizeof(path)) <= 0) return false;
    std::string_view executable(path);
    constexpr std::string_view data = "/System/Volumes/Data";
    if (executable.starts_with(data)) executable.remove_prefix(data.size());
    if (executable.starts_with(app) && executable.substr(app.size()).starts_with("/")) return false;
    return !mapped || passiveMapping(pid, file);
}
