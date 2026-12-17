#include <linux/atomic.h>
#include <linux/delay.h>
#include <linux/init.h>
#include <linux/kernel.h>
#include <linux/list.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/proc_fs.h>
#include <linux/random.h>
#include <linux/seq_file.h>
#include <linux/slab.h>
#include <linux/version.h>
#include <linux/workqueue.h>

#define PROC_NAME "tsulab"
#define WQ_NAME "tsulab_queue"

#define MAX_WORKS 256U
#define MAX_STAGES 64U
#define MAX_STAGE_MS 60000U

struct tsulab_work {
    struct work_struct work;
    struct list_head node;
    unsigned int id;
    unsigned int stages;
    unsigned int stage_ms;
    atomic_t started;
    atomic_t completed;
    atomic_t cancelled;
};

static struct workqueue_struct *tsulab_wq;
static struct proc_dir_entry *tsulab_proc;
static LIST_HEAD(tsulab_works);
static DEFINE_MUTEX(tsulab_lock);
static atomic_t tsulab_stopping = ATOMIC_INIT(0);
static unsigned int tsulab_queued;

static unsigned int num_works = 5;
module_param(num_works, uint, 0444);
MODULE_PARM_DESC(num_works, "Number of works queued at module load (default: 5)");

static unsigned int max_active = 2;
module_param(max_active, uint, 0444);
MODULE_PARM_DESC(max_active, "Maximum number of simultaneously executed works (default: 2)");

static unsigned int min_stages = 2;
module_param(min_stages, uint, 0444);
MODULE_PARM_DESC(min_stages, "Minimum random number of stages per work (default: 2)");

static unsigned int max_stages = 5;
module_param(max_stages, uint, 0444);
MODULE_PARM_DESC(max_stages, "Maximum random number of stages per work (default: 5)");

static unsigned int min_stage_ms = 1000;
module_param(min_stage_ms, uint, 0444);
MODULE_PARM_DESC(min_stage_ms, "Minimum random duration of one stage in ms, at least 1000 (default: 1000)");

static unsigned int max_stage_ms = 2000;
module_param(max_stage_ms, uint, 0444);
MODULE_PARM_DESC(max_stage_ms, "Maximum random duration of one stage in ms (default: 2000)");

static void tsulab_work_handler(struct work_struct *work)
{
    struct tsulab_work *item = container_of(work, struct tsulab_work, work);
    unsigned int stage;
    unsigned int completed = 0;

    atomic_set(&item->started, 1);
    pr_info("tsulab: work %u started (%u stages, %u ms per stage)\n",
            item->id, item->stages, item->stage_ms);

    for (stage = 0; stage < item->stages; stage++) {
        if (atomic_read(&tsulab_stopping))
            break;

        pr_info("tsulab: work %u: stage %u/%u\n",
                item->id, stage + 1, item->stages);

        msleep(item->stage_ms);

        completed = stage + 1;
        atomic_set(&item->completed, completed);
    }

    if (completed == item->stages) {
        atomic_set(&item->cancelled, 0);
        pr_info("tsulab: work %u finished: completed %u/%u stages\n",
                item->id, completed, item->stages);
    } else {
        atomic_set(&item->cancelled, 1);
        pr_info("tsulab: work %u cancelled: completed %u/%u stages\n",
                item->id, completed, item->stages);
    }
}

static int tsulab_proc_show(struct seq_file *m, void *v)
{
    struct tsulab_work *item;

    mutex_lock(&tsulab_lock);
    seq_puts(m, "tsulab workqueue status\n");
    seq_printf(m, "queue: %s, max_active: %u, works: %u, stopping: %d\n",
               WQ_NAME, max_active, tsulab_queued,
               atomic_read(&tsulab_stopping));

    list_for_each_entry(item, &tsulab_works, node) {
        int done = atomic_read(&item->completed);
        const char *state;

        if (done >= (int)item->stages)
            state = "completed";
        else if (atomic_read(&item->cancelled))
            state = "cancelled";
        else if (atomic_read(&item->started))
            state = "running";
        else
            state = "queued";

        seq_printf(m, "work %u: %s %d/%u stages (%u ms/stage)\n",
                   item->id, state, done, item->stages, item->stage_ms);
    }
    mutex_unlock(&tsulab_lock);

    return 0;
}

static int tsulab_proc_open(struct inode *inode, struct file *file)
{
    return single_open(file, tsulab_proc_show, NULL);
}

#if LINUX_VERSION_CODE >= KERNEL_VERSION(5, 6, 0)
static const struct proc_ops tsulab_proc_ops = {
    .proc_open = tsulab_proc_open,
    .proc_read = seq_read,
    .proc_lseek = seq_lseek,
    .proc_release = single_release,
};
#else
static const struct file_operations tsulab_proc_ops = {
    .owner = THIS_MODULE,
    .open = tsulab_proc_open,
    .read = seq_read,
    .llseek = seq_lseek,
    .release = single_release,
};
#endif

static void tsulab_cancel_and_free_works(bool log_status)
{
    struct tsulab_work *item, *tmp;
    unsigned int completed = 0;
    unsigned int cancelled = 0;

    atomic_set(&tsulab_stopping, 1);

    list_for_each_entry(item, &tsulab_works, node)
        cancel_work_sync(&item->work);

    if (tsulab_wq)
        flush_workqueue(tsulab_wq);

    mutex_lock(&tsulab_lock);
    list_for_each_entry_safe(item, tmp, &tsulab_works, node) {
        int done = atomic_read(&item->completed);

        list_del(&item->node);
        tsulab_queued--;

        if (done >= (int)item->stages) {
            completed++;
            if (log_status)
                pr_info("tsulab: work %u final status: completed (%d/%u stages)\n",
                        item->id, done, item->stages);
        } else {
            cancelled++;
            if (log_status)
                pr_info("tsulab: work %u final status: cancelled (%d/%u stages)\n",
                        item->id, done, item->stages);
        }

        kfree(item);
    }
    mutex_unlock(&tsulab_lock);

    if (log_status)
        pr_info("tsulab: all %u works accounted for: %u completed, %u cancelled\n",
                completed + cancelled, completed, cancelled);
}

static int __init tsulab_init(void)
{
    struct tsulab_work *item;
    unsigned int i;
    unsigned int stage_range;
    unsigned int ms_range;
    int ret = 0;

    if (num_works == 0 || num_works > MAX_WORKS) {
        pr_err("tsulab: num_works must be in range 1..%u\n", MAX_WORKS);
        return -EINVAL;
    }
    if (max_active == 0 || max_active > MAX_WORKS) {
        pr_err("tsulab: max_active must be in range 1..%u\n", MAX_WORKS);
        return -EINVAL;
    }
    if (min_stages == 0 || min_stages > MAX_STAGES ||
        max_stages < min_stages || max_stages > MAX_STAGES) {
        pr_err("tsulab: invalid stages range %u..%u (allowed 1..%u)\n",
               min_stages, max_stages, MAX_STAGES);
        return -EINVAL;
    }
    if (min_stage_ms < 1000 || min_stage_ms > MAX_STAGE_MS ||
        max_stage_ms < min_stage_ms || max_stage_ms > MAX_STAGE_MS) {
        pr_err("tsulab: invalid stage duration range %u..%u ms (min is 1000 ms)\n",
               min_stage_ms, max_stage_ms);
        return -EINVAL;
    }

    atomic_set(&tsulab_stopping, 0);

    tsulab_wq = alloc_workqueue(WQ_NAME, WQ_UNBOUND, max_active);
    if (!tsulab_wq) {
        pr_err("tsulab: failed to create workqueue '%s'\n", WQ_NAME);
        return -ENOMEM;
    }
    pr_info("tsulab: created workqueue '%s' (max_active=%u)\n",
            WQ_NAME, max_active);

    tsulab_proc = proc_create(PROC_NAME, 0444, NULL, &tsulab_proc_ops);
    if (!tsulab_proc) {
        pr_err("tsulab: failed to create /proc/%s\n", PROC_NAME);
        destroy_workqueue(tsulab_wq);
        tsulab_wq = NULL;
        return -ENOMEM;
    }

    stage_range = max_stages - min_stages + 1;
    ms_range = max_stage_ms - min_stage_ms + 1;

    for (i = 0; i < num_works; i++) {
        unsigned int stages = min_stages + get_random_u32_below(stage_range);
        unsigned int stage_ms = min_stage_ms + get_random_u32_below(ms_range);

        item = kzalloc(sizeof(*item), GFP_KERNEL);
        if (!item) {
            pr_err("tsulab: failed to allocate work %u\n", i + 1);
            ret = -ENOMEM;
            goto fail;
        }

        item->id = i + 1;
        item->stages = stages;
        item->stage_ms = stage_ms;
        atomic_set(&item->started, 0);
        atomic_set(&item->completed, 0);
        atomic_set(&item->cancelled, 0);
        INIT_WORK(&item->work, tsulab_work_handler);

        mutex_lock(&tsulab_lock);
        list_add_tail(&item->node, &tsulab_works);
        tsulab_queued++;
        mutex_unlock(&tsulab_lock);

        pr_info("tsulab: queued work %u: %u stages x %u ms\n",
                item->id, item->stages, item->stage_ms);

        if (!queue_work(tsulab_wq, &item->work)) {
            pr_err("tsulab: queue_work failed for work %u\n", item->id);
            ret = -EIO;
            goto fail;
        }
    }

    pr_info("Welcome to the Tomsk State University\n");
    pr_info("tsulab: init finished immediately, %u works queued\n", tsulab_queued);
    return 0;

fail:
    proc_remove(tsulab_proc);
    tsulab_proc = NULL;
    tsulab_cancel_and_free_works(false);
    if (tsulab_wq) {
        destroy_workqueue(tsulab_wq);
        tsulab_wq = NULL;
    }
    return ret;
}

static void __exit tsulab_exit(void)
{
    proc_remove(tsulab_proc);
    tsulab_proc = NULL;

    pr_info("tsulab: unloading: awaiting cancellation/completion of all works\n");
    tsulab_cancel_and_free_works(true);

    if (tsulab_wq) {
        destroy_workqueue(tsulab_wq);
        tsulab_wq = NULL;
    }

    pr_info("tsulab: workqueue '%s' destroyed, no kernel objects left\n", WQ_NAME);
    pr_info("Tomsk State University forever!\n");
}

module_init(tsulab_init);
module_exit(tsulab_exit);

MODULE_LICENSE("GPL");
MODULE_AUTHOR("Tomsk State University student");
MODULE_DESCRIPTION("Tomsk State University lab 4 workqueue kernel module");
MODULE_VERSION("1.0");
