import { createRouter, createWebHistory } from "vue-router";
import KnowledgeBase from "./views/KnowledgeBase.vue";
import Records from "./views/Records.vue";
const AdminContent = () => import("./views/AdminContent.vue");
const AdminTaxonomy = () => import("./views/AdminTaxonomy.vue");

export default createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", redirect: "/learning/knowledge" },
    { path: "/learning/knowledge", name: "knowledge", component: KnowledgeBase },
    { path: "/learning/knowledge/:id(\\d+)", name: "course", component: KnowledgeBase },
    { path: "/learning/records", name: "records", component: Records },
    { path: "/learning/admin", name: "admin", component: AdminContent },
    { path: "/learning/admin/taxonomy", name: "taxonomy", component: AdminTaxonomy },
    { path: "/:p(.*)*", redirect: "/learning/knowledge" },
  ],
});
