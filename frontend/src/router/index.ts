import { createRouter, createWebHistory } from "vue-router";

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", name: "shelf", component: () => import("@/views/Shelf.vue") },
    {
      path: "/books/:bookId",
      name: "reader",
      component: () => import("@/views/Reader.vue"),
      props: (route) => ({ bookId: Number(route.params.bookId) }),
    },
    { path: "/providers", name: "providers", component: () => import("@/views/Providers.vue") },
    { path: "/usage", name: "usage", component: () => import("@/views/Usage.vue") },
    { path: "/tasks", name: "tasks", component: () => import("@/views/Tasks.vue") },
    { path: "/manage", name: "manage", component: () => import("@/views/Manage.vue") },
    {
      path: "/books/:bookId/cast",
      name: "cast",
      component: () => import("@/views/Cast.vue"),
      props: (route) => ({ bookId: Number(route.params.bookId) }),
    },
    {
      path: "/books/:bookId/voices",
      name: "voices",
      component: () => import("@/views/Voices.vue"),
      props: (route) => ({ bookId: Number(route.params.bookId) }),
    },
  ],
});

export default router;
