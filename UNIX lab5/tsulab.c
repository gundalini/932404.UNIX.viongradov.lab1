#include <linux/bio.h>
#include <linux/blk-mq.h>
#include <linux/blkdev.h>
#include <linux/highmem.h>
#include <linux/init.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/moduleparam.h>
#include <linux/numa.h>
#include <linux/string.h>

#define DEVICE_NAME "tsulab"
#define TAG_SET_QUEUE_DEPTH 128

#define DEFAULT_CAPACITY_MB (1024ULL * 1024ULL)
#define MAX_CAPACITY_MB ((1ULL << 32) - 1ULL)

static unsigned long long capacity_mb = DEFAULT_CAPACITY_MB;
module_param(capacity_mb, ullong, 0444);
MODULE_PARM_DESC(capacity_mb,
		 "Device capacity in MiB (default: 1048576 = 1 TiB)");

static int tsulab_major;
static struct blk_mq_tag_set tsulab_tag_set;
static struct gendisk *tsulab_disk;

static blk_status_t tsulab_queue_rq(struct blk_mq_hw_ctx *hctx,
				    const struct blk_mq_queue_data *bd)
{
	struct request *rq = bd->rq;
	struct req_iterator iter;
	struct bio_vec bvec;
	blk_status_t status = BLK_STS_OK;

	(void)hctx;

	blk_mq_start_request(rq);

	switch (req_op(rq)) {
	case REQ_OP_READ:
		rq_for_each_segment(bvec, rq, iter) {
			void *addr = kmap_local_page(bvec.bv_page);

			memset(addr + bvec.bv_offset, 0, bvec.bv_len);
			kunmap_local(addr);
		}
		break;
	case REQ_OP_FLUSH:
		break;
	default:
		status = BLK_STS_NOTSUPP;
		break;
	}

	blk_mq_end_request(rq, status);
	return BLK_STS_OK;
}

static const struct blk_mq_ops tsulab_mq_ops = {
	.queue_rq = tsulab_queue_rq,
};

static const struct block_device_operations tsulab_fops = {
	.owner = THIS_MODULE,
};

static int __init tsulab_init(void)
{
	struct queue_limits lim = {
		.logical_block_size = SECTOR_SIZE,
		.physical_block_size = SECTOR_SIZE,
	};
	sector_t sectors;
	int ret;

	if (capacity_mb == 0 || capacity_mb > MAX_CAPACITY_MB) {
		pr_err("tsulab: capacity_mb must be in range 1..%llu\n",
		       MAX_CAPACITY_MB);
		return -EINVAL;
	}

	sectors = (sector_t)(capacity_mb << (20 - SECTOR_SHIFT));

	tsulab_major = register_blkdev(0, DEVICE_NAME);
	if (tsulab_major < 0) {
		pr_err("tsulab: register_blkdev failed: %d\n", tsulab_major);
		return tsulab_major;
	}

	tsulab_tag_set.ops = &tsulab_mq_ops;
	tsulab_tag_set.nr_hw_queues = 1;
	tsulab_tag_set.queue_depth = TAG_SET_QUEUE_DEPTH;
	tsulab_tag_set.numa_node = NUMA_NO_NODE;
	tsulab_tag_set.flags = BLK_MQ_F_SHOULD_MERGE;

	ret = blk_mq_alloc_tag_set(&tsulab_tag_set);
	if (ret) {
		pr_err("tsulab: blk_mq_alloc_tag_set failed: %d\n", ret);
		goto err_unregister;
	}

	tsulab_disk = blk_mq_alloc_disk(&tsulab_tag_set, &lim, NULL);
	if (IS_ERR(tsulab_disk)) {
		ret = PTR_ERR(tsulab_disk);
		tsulab_disk = NULL;
		pr_err("tsulab: blk_mq_alloc_disk failed: %d\n", ret);
		goto err_free_tag_set;
	}

	tsulab_disk->major = tsulab_major;
	tsulab_disk->first_minor = 0;
	tsulab_disk->minors = 1;
	tsulab_disk->fops = &tsulab_fops;
	tsulab_disk->flags |= GENHD_FL_NO_PART;
	strscpy(tsulab_disk->disk_name, DEVICE_NAME, DISK_NAME_LEN);
	set_capacity(tsulab_disk, sectors);
	set_disk_ro(tsulab_disk, true);

	ret = add_disk(tsulab_disk);
	if (ret) {
		pr_err("tsulab: add_disk failed: %d\n", ret);
		goto err_put_disk;
	}

	pr_info("tsulab: loaded /dev/%s (major=%d, capacity=%llu MiB, read-only, blk-mq synchronous)\n",
		DEVICE_NAME, tsulab_major, capacity_mb);
	return 0;

err_put_disk:
	put_disk(tsulab_disk);
	tsulab_disk = NULL;
err_free_tag_set:
	blk_mq_free_tag_set(&tsulab_tag_set);
err_unregister:
	unregister_blkdev(tsulab_major, DEVICE_NAME);
	return ret;
}

static void __exit tsulab_exit(void)
{
	if (tsulab_disk) {
		del_gendisk(tsulab_disk);
		put_disk(tsulab_disk);
		tsulab_disk = NULL;
	}

	blk_mq_free_tag_set(&tsulab_tag_set);

	if (tsulab_major > 0) {
		unregister_blkdev(tsulab_major, DEVICE_NAME);
		tsulab_major = 0;
	}

	pr_info("tsulab: unloaded, /dev/%s removed\n", DEVICE_NAME);
}

module_init(tsulab_init);
module_exit(tsulab_exit);

MODULE_LICENSE("GPL");
MODULE_AUTHOR("Tomsk State University student");
MODULE_DESCRIPTION("Synchronous blk-mq block device returning zeros on read");
MODULE_VERSION("1.0");
