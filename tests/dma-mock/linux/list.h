#ifndef NV_RS_MOCK_LINUX_LIST_H
#define NV_RS_MOCK_LINUX_LIST_H
/* The list node that pci_adapter.h embeds in a structure. No fixture on this path links a list. */
struct list_head {
    struct list_head *next, *prev;
};
#endif
