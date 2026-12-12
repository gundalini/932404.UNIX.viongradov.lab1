#include <linux/init.h>
#include <linux/kernel.h>
#include <linux/ktime.h>
#include <linux/module.h>
#include <linux/proc_fs.h>
#include <linux/timekeeping.h>
#include <linux/uaccess.h>
#include <linux/version.h>

#define PROC_NAME "tsulab"
#define SESSION_START_DEFAULT 1799427600ULL

static struct proc_dir_entry *tsulab_proc;

static unsigned long long session_start = SESSION_START_DEFAULT;
module_param(session_start, ullong, 0444);
MODULE_PARM_DESC(session_start,
                 "Session start time as Unix seconds (default: 2027-01-09 00:00 Asia/Tomsk)");

static ssize_t tsulab_read(struct file *file, char __user *user_buffer,
                           size_t buffer_length, loff_t *offset)
{
    char text[128];
    size_t length;
    size_t chunk;
    unsigned long long until_session;
    time64_t now;

    (void)file;

    if (*offset < 0)
        return -EINVAL;

    now = ktime_get_real_seconds();
    if (now < 0)
        now = 0;

    until_session = session_start > (unsigned long long)now
                        ? session_start - (unsigned long long)now
                        : 0ULL;

    length = scnprintf(text, sizeof(text),
                       "Seconds until session: %llu\n", until_session);

    if (*offset >= length)
        return 0;

    chunk = length - (size_t)*offset;
    if (chunk > buffer_length)
        chunk = buffer_length;

    if (copy_to_user(user_buffer, text + *offset, chunk))
        return -EFAULT;

    *offset += chunk;
    return chunk;
}

#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 6, 0)
static const struct proc_ops tsulab_proc_ops = {
    .proc_read = tsulab_read,
};
#else
static const struct file_operations tsulab_proc_ops = {
    .read = tsulab_read,
};
#endif

static int __init tsulab_init(void)
{
    tsulab_proc = proc_create(PROC_NAME, 0444, NULL, &tsulab_proc_ops);
    if (!tsulab_proc) {
        pr_err("tsulab: failed to create /proc/%s\n", PROC_NAME);
        return -ENOMEM;
    }

    pr_info("Welcome to the Tomsk State University\n");

    return 0;
}

static void __exit tsulab_exit(void)
{
    proc_remove(tsulab_proc);
    pr_info("Tomsk State University forever!\n");
}

module_init(tsulab_init);
module_exit(tsulab_exit);

MODULE_LICENSE("GPL");
MODULE_AUTHOR("Tomsk State University student");
MODULE_DESCRIPTION("Tomsk State University lab 3 procfs kernel module");
MODULE_VERSION("1.0");
